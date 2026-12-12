"""Quote active per-actor references, then bind one approval to one image request."""
import copy
import hashlib
import secrets
import threading
import time

from .character_references import (DEFAULT_STRENGTH, TYPES, MAX_REFERENCES, load_image,
                                   validate_references, validate_strength)
from .iterative_comic_render import build_settings, _digest
from .iterative_page_rendering import _apply_render_options, _page

ANLAS = 5
_tickets = {}
_lock = threading.Lock()


def candidates(project, audit):
    """Only actors remaining in the finalized prompts participate, once per image/type."""
    # Still-life slots also have image prompts, but have no actor to reference.
    visible = dict.fromkeys(a['actor'] for a in audit['actors'] if a.get('actor') and not a.get('actorless_panel'))
    entries = {row['id']: row for row in project.get('characters_ko', [])
               if row.get('id') in visible and row.get('references')}
    result = {}
    for actor in visible:
        row = entries.get(actor)
        if not row:
            continue
        for ref in validate_references(row['references']):
            if not ref['enabled']:
                continue
            key = (ref['id'], ref['type'])
            strength = ref.get('strength', DEFAULT_STRENGTH)
            # One charge per image/type. The first visible actor sets the default.
            item = result.setdefault(key, dict(id=key[0], type=key[1], strength=strength, actors=[]))
            name = row.get('name') or project['cast'][actor].get('name') or actor
            item['actors'].append(dict(id=actor, name=name, strength=strength))
    return list(result.values())


def _select(items, choices):
    if choices is None:
        choices = [item['type'] for item in items]
    if not isinstance(choices, list) or len(choices) != len(items):
        raise ValueError('참조 선택 목록이 바뀌었어요. 비용을 다시 확인해 주세요.')
    picked = {}
    for item, choice in zip(items, choices):
        if choice is None:
            continue
        kind, strength = choice, item['strength']
        if isinstance(choice, dict):
            if set(choice) != {'type', 'strength'}:
                raise ValueError('참조 유형과 강도를 확인해 주세요.')
            kind, strength = choice['type'], validate_strength(choice['strength'])
        if kind not in TYPES:
            raise ValueError('참조 유형을 확인해 주세요.')
        # Changing a type can merge rows. Match the first checked row in the dialog.
        target = picked.setdefault((item['id'], kind), dict(id=item['id'], type=kind, strength=strength, actors=[]))
        for actor in item['actors']:
            if not any(a['id'] == actor['id'] for a in target['actors']):
                target['actors'].append(actor)
    return list(picked.values())


def _binding(wb, project, page, settings, audit, key_hash, items):
    return _digest([str(wb.directory), project['id'], page['id'], settings, audit['source_sha256'],
                    key_hash, items])


def _issue(bindings, selected, base_status):
    now = time.monotonic()
    token = secrets.token_urlsafe(32)
    with _lock:
        for key in [k for k, v in _tickets.items() if v[0] <= now]:
            del _tickets[key]
        _tickets[token] = (now + 900, frozenset(bindings), copy.deepcopy(selected), base_status)
    return token


class AutoApproval:
    """An in-memory budget for one book. Each new page still requires a single-use ticket."""
    def __init__(self, run, characters, approval, accounts, completed=()):
        self.project_id = run['project_id']
        self.maximum = run['max_pages']
        self.accounts = frozenset(accounts)
        self.links = {(c.get('id') or f'actor{i}', r['id'], r['type'], r.get('strength', DEFAULT_STRENGTH))
                      for i, c in enumerate(characters, 1)
                      for r in validate_references(c.get('references', [])) if r['enabled']}
        count = len({(image, kind) for _, image, kind, _ in self.links})
        self.pages = set(completed)
        self.remaining = (self.maximum - len(self.pages)) * min(MAX_REFERENCES, count) * ANLAS
        expected = dict(unit=ANLAS, max_pages=self.maximum, max_anlas=self.remaining)
        if (not run['render_images'] or not self.accounts or self.remaining <= 0 or approval != expected
                or any(type(v) is not int for v in approval.values())):
            raise ValueError('참조 수 또는 최대 비용이 달라졌어요. 자동 완성 비용을 다시 확인해 주세요.')

    def authorize(self, wb, project, original):
        # Called under the app lock. Reserve once, even if a response is lost.
        page = copy.deepcopy(original)
        if (project['id'] != self.project_id or page['id'] in self.pages
                or len(project['pages']) > self.maximum or len(self.pages) >= self.maximum):
            return None
        _apply_render_options(project, page, {})
        page['seed'] = build_settings(project, page)[0]['seed']
        settings, audit = build_settings(project, page)
        items = candidates(project, audit)
        cost = len(items) * ANLAS
        if not items or len(items) > MAX_REFERENCES or cost > self.remaining:
            return None
        for item in items:
            for actor in item['actors']:
                if (actor['id'], item['id'], item['type'], actor['strength']) not in self.links:
                    return None
        bindings = [_binding(wb, project, page, settings, audit, key, items) for key in self.accounts]
        # The live allowance check in render_page must still match 'free' before sending.
        token = _issue(bindings, items, 'free')
        self.pages.add(page['id'])
        self.remaining -= cost
        return dict(reference_ticket=token, seed=page['seed'], anlas_confirmed=True)


def quote(wb, project, gid, data, api_key, base):
    """No image bytes or account secrets leave the server during a quote."""
    if not any(c.get('references') for c in project.get('characters_ko', [])):
        return base
    page = copy.deepcopy(_page(project, gid))
    if data.get('is_inpaint'):
        return dict(base, reference_unavailable='V5 부분 수정에는 참조 이미지가 적용되지 않으며 참조 비용도 없습니다.')
    from .image_studio import prepare_request
    fields = ('image_settings', 'prompt_overrides', 'source_sha256', 'seed', 'reroll')
    request = {k: data[k] for k in fields if k in data}
    if data.get('is_studio'):
        request = prepare_request(wb, project, page, request)
    _apply_render_options(project, page, request)
    settings, audit = build_settings(project, page)
    items = candidates(project, audit)
    if not items:
        return base
    page['seed'] = settings['seed']
    settings, audit = build_settings(project, page)
    fingerprint = _binding(wb, project, page, settings, audit, hashlib.sha256(api_key.encode()).hexdigest(), items)
    if data.get('reference_basis', fingerprint) != fingerprint:
        raise ValueError('인물, 이미지 또는 계정이 바뀌었어요. 비용을 다시 확인해 주세요.')
    selected = _select(items, data.get('reference_choices'))
    extra = len(selected) * ANLAS
    total = extra if base['anlas_status'] == 'free' else None
    number = next(i for i, p in enumerate(project['pages'], 1) if p['id'] == gid)
    result = dict(base, reference_items=items, reference_selected=selected, reference_anlas=extra,
                  page_number=number, reference_unit=ANLAS, reference_basis=fingerprint,
                  reference_limit=MAX_REFERENCES,
                  visible_actors=len({a['actor'] for a in audit['actors'] if a['actor']}),
                  reference_seed=settings['seed'], base_anlas_status=base['anlas_status'],
                  exact_anlas=total, requires_confirmation=bool(base['can_generate'] and
                  (extra or base['requires_confirmation'])))
    if extra and base['can_generate']:
        result.update(anlas_status='paid', message='참조 사용으로 Anlas가 추가됩니다.')
    if base['can_generate'] and len(selected) <= MAX_REFERENCES:
        result['reference_ticket'] = _issue([fingerprint], selected, base['anlas_status'])
    return result


def redeem(wb, project, page, settings, audit, api_key, request):
    token = request.get('reference_ticket')
    with _lock:
        ticket = _tickets.pop(token, None) if isinstance(token, str) else None
    fingerprint = _binding(wb, project, page, settings, audit, hashlib.sha256(api_key.encode()).hexdigest(),
                           candidates(project, audit))
    if not ticket or ticket[0] <= time.monotonic() or fingerprint not in ticket[1]:
        raise ValueError('참조 승인이 만료되었거나 생성 조건이 바뀌었어요. 비용을 다시 확인해 주세요.')
    _, _, selected, base_status = ticket
    if (selected or base_status != 'free') and request.get('anlas_confirmed') is not True:
        raise ValueError('참조 사용 전 Anlas 비용을 확인해 주세요.')
    images = [(r['type'], load_image(wb.directory, r['id']), r['strength']) for r in selected]
    return dict(items=selected, images=images, cost=len(images) * ANLAS, base_status=base_status)
