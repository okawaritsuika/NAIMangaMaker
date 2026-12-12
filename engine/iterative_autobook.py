"""Checkpointed editorial loop; each model operation commits independently."""
import copy
import random
import re
import threading
import time

from .iterative_comic import identity, now, read, save
from .iterative_recovery import digest, disk_project
from .translation_modes import options, project_options, prompt_version


def limits(target):
    delta = min(2, max(1, round(target * .1)))
    return max(1, target - delta), target + delta


def rendered(page):
    return bool(page.get('image_url')) and page.get('status') == 'rendered' and not page.get('stale')


def _dialogue_choice(run):
    brief = run.get('brief')
    choice = brief.get('dialogue') if isinstance(brief, dict) else None
    return choice if choice in ('none', 'with') else None


def writer_instruction(decision):
    """Use editorial evidence in the next request, never as accepted story state."""
    instruction = decision['instruction']
    if decision.get('should_end'):
        return instruction
    notes = decision.get('editorial', {})
    for field, label in (('visible_evidence', 'The next image must make visible'),
                         ('camera_goal', 'Frame the evidence this way')):
        value = notes.get(field) if isinstance(notes, dict) else None
        if isinstance(value, str) and value.strip() and value.strip() not in instruction:
            instruction += '\n' + label + ': ' + value.strip()
    if decision['action'] == 'finish':
        instruction += '\nAdvance the established resolution through the requested visible step. No new conflict or sequel hook. Set ended=true only when the actual panels show an earned resolution and final image.'
    return instruction


class AutoBooks:
    def __init__(self, app):
        self.app = app
        self.reference_approvals = {}
        self.load_runs('_auto', 'a', 'target_pages')

    def load_runs(self, subdirectory, prefix, target_field):
        self.runs = {}
        self.threads = {}
        for path in (self.app.workbench.directory / subdirectory).glob(prefix + '*.json'):
            try:
                run = read(path)
                if (not isinstance(run, dict) or run['id'] != path.stem or
                        not re.fullmatch(prefix + r'[0-9a-f]{12}', run['id']) or
                        run['status'] not in ('running', 'paused', 'failed', 'complete', 'interrupted') or
                        type(run[target_field]) is not int or not isinstance(run['created'], str) or
                        not isinstance(run.get('updated', ''), str)):
                    continue
                self.app.workbench.folder(run['project_id'])
            except (OSError, ValueError, KeyError, TypeError):
                # Isolate unreadable records without rewriting them.
                continue
            if run['status'] == 'running':
                run.update(status='paused', pause_requested=False,
                           message='서버가 중단되었어요. 저장된 단계부터 재개할 수 있어요.')
                self.persist(run)
            self.runs[run['id']] = run

    def persist(self, run):
        run['updated'] = now()
        save(self.app.workbench.directory / '_auto' / (run['id'] + '.json'), run)

    def get(self, rid):
        if rid not in self.runs:
            raise FileNotFoundError(rid)
        return self.runs[rid]

    def public(self, run):
        with self.app.lock:
            value = {k: copy.deepcopy(run.get(k)) for k in (
                'id', 'status', 'message', 'project_id', 'current_job_id', 'reason',
                'reason_ko', 'updated', 'created', 'pause_requested', 'adjusted_target_pages',
                'render_images', 'generation_options', 'panels_per_page', 'min_panels_per_page', 'max_panels_per_page', 'min_pages', 'max_pages')}
            project = disk_project(self.app.workbench, run['project_id']) or {}
            step = run.get('step') or {}
            if run['status'] == 'paused' and step.get('confirm_references') and not step.get('job_id'):
                value['reference_page_id'] = step['target']
            if run['status'] in ('paused','failed') and step.get('kind') == 'render' and step.get('job_id'):
                if self.app.jobs.get(step['job_id'], {}).get('status') in ('failed', 'interrupted'):
                    value['image_retry_id'] = step['job_id']
            value['last_decision'] = copy.deepcopy(run.get('decisions', [])[-1]) if run.get('decisions') else None
            value['progress'] = dict(pages=len(project.get('pages', [])),
                panels=len(project.get('panels', [])), target_pages=run['target_pages'],
                rendered_pages=sum(rendered(p) for p in project.get('pages', [])))
            if (run['status'] in ('paused', 'failed') and run.get('render_images')
                    and run['id'] not in self.reference_approvals and not value.get('image_retry_id')
                    and step.get('reference_offer', True)
                    and value['progress']['rendered_pages'] < run.get('max_pages', 0)
                    and any(r.get('enabled') for c in project.get('characters_ko', [])
                            for r in c.get('references', []))):
                value['reference_offer'] = True
            return value

    def list(self):
        with self.app.lock:
            rows = []
            for run in sorted(self.runs.values(), key=lambda r: r['created'], reverse=True):
                try:
                    rows.append(self.public(run))
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    # A damaged project must not hide unrelated projects or runs.
                    continue
            return rows

    def guard(self, pid, run_id=None):
        if any(r['project_id'] == pid and r['status'] == 'running' and r['id'] != run_id
               for r in self.runs.values()):
            raise ValueError('자동 완성이 진행 중이에요. 일시정지가 완료된 뒤 수정해 주세요.')

    def start(self, payload, *, reference_accounts=()):
        from .iterative_comic_server import validate_job_payload
        with self.app.lock:
            target = payload.get('target_pages')
            low = payload.get('min_panels_per_page', payload.get('panels_per_page'))
            count = payload.get('max_panels_per_page', payload.get('panels_per_page', low))
            if type(low) is not int or type(count) is not int or not 1 <= low <= count <= 5:
                raise ValueError('페이지당 최소·최대 컷 수는 1~5이며 최소가 최대보다 클 수 없어요.')
            if type(target) is not int or not 1 <= target <= 30 or type(count) is not int or not 1 <= count <= 5:
                raise ValueError('목표 페이지는 1~30, 페이지당 컷 수는 1~5로 지정해 주세요.')
            if type(payload.get('render_images', True)) is not bool:
                raise ValueError('그림 생성 여부를 확인해 주세요.')
            if any(r['status'] == 'running' for r in self.runs.values()):
                raise ValueError('다른 자동 완성이 진행 중이에요. 완료하거나 일시정지한 뒤 시작해 주세요.')
            pid = payload.get('project_id') or identity('p')
            self.app.workbench.folder(pid)
            if pid in self.app.active:
                raise ValueError('이 작품의 진행 중 요청이 끝난 뒤 시작해 주세요.')
            project = disk_project(self.app.workbench, pid)
            brief = copy.deepcopy(payload.get('brief', {}))
            if payload.get('project_id') and project is None:
                raise FileNotFoundError(pid)
            if not project:
                if not isinstance(brief, dict):
                    raise ValueError('이야기 설정을 확인해 주세요.')
                brief['count'] = min(2, low)
                brief['_auto_prepare_cast'] = True
                validate_job_payload('create', brief)
            generation_options = (project_options(project, payload.get('generation_options')) if project else
                                  options(payload.get('generation_options'), options(brief.get('generation_options'))))
            if not project:
                brief['generation_options'] = generation_options
                if prompt_version(generation_options) == 'v2':
                    brief['_comic_budget'] = dict(target_pages=target, panels_per_page=[low, count])
            minimum, maximum = limits(target)
            if project and len(project.get('pages', [])) > maximum:
                raise ValueError('이미 만든 페이지보다 큰 전체 목표를 지정해 주세요.')
            run = dict(id=identity('a'), status='running', created=now(), project_id=pid,
                target_pages=target, panels_per_page=count, min_panels_per_page=low, max_panels_per_page=count, page_targets={}, min_pages=minimum, max_pages=maximum,
                render_images=payload.get('render_images', True), brief=brief, generation_options=generation_options,
                message='자동 완성을 준비하고 있어요.', reason='', reason_ko='',
                current_job_id=None, step=None, sequence=0, decisions=[], stop=False,
                pause_requested=False, last_project_sha256=digest(project))
            if 'reference_approval' in payload:
                from .reference_cost import AutoApproval
                actors = project['characters_ko'] if project else brief.get('characters', [])
                completed = [p['id'] for p in (project or {}).get('pages', []) if rendered(p)]
                self.reference_approvals[run['id']] = AutoApproval(
                    run, actors, payload['reference_approval'], reference_accounts, completed)
            self.runs[run['id']] = run
            self.persist(run)
            self.launch(run)
            return dict(run_id=run['id'])

    def launch(self, run):
        thread = threading.Thread(target=self.loop, args=(run['id'],), daemon=True)
        self.threads[run['id']] = thread
        thread.start()

    def pause(self, rid):
        with self.app.lock:
            run = self.get(rid)
            if run['status'] == 'running':
                run.update(pause_requested=True, message='현재 요청을 보존한 뒤 일시정지해요.')
                self.persist(run)
            return self.public(run)

    def resume(self, rid, image_request=None, *, reference_accounts=()):
        with self.app.lock:
            run = self.get(rid)
            if run['status'] == 'complete' or run['status'] == 'running':
                return self.public(run)
            if any(r['status'] == 'running' for r in self.runs.values()) or run['project_id'] in self.app.active:
                raise ValueError('진행 중인 요청이 끝난 뒤 재개해 주세요.')
            project = disk_project(self.app.workbench, run['project_id'])
            step = run.get('step')
            if step and not step.get('job_id'):
                matches = [j for j in self.app.jobs.values() if j.get('auto_run_id') == rid and j.get('auto_step_key') == step['key']]
                if matches:
                    step['job_id'] = max(matches, key=lambda j: j['created'])['id']
            if digest(project) != run.get('last_project_sha256') and not (step and step.get('job_id')):
                # User edits while paused become the new accepted story, never a stale decision.
                run.update(step=None, stop=False, last_project_sha256=digest(project))
                step = None
            approval = None
            if image_request and 'reference_approval' in image_request:
                from .reference_cost import AutoApproval
                if not self.public(run).get('reference_offer'):
                    raise ValueError('진행 상태가 달라졌어요. 저장된 결과를 확인해 주세요.')
                completed = [p['id'] for p in project['pages'] if rendered(p)]
                approval = AutoApproval(run, project['characters_ko'], image_request['reference_approval'],
                                        reference_accounts, completed)
            if step and step['kind'] == 'render' and not step.get('job_id') and not step.get('confirm_references'):
                # A server restart invalidates any queued single-use ticket. Replan before sending.
                if rid not in self.reference_approvals:
                    run['step'] = step = None
            if step and step.get('confirm_references') and not step.get('job_id'):
                if approval:
                    page = next(p for p in project['pages'] if p['id'] == step['target'])
                    request = approval.authorize(self.app.workbench, project, page)
                    if not request:
                        raise ValueError('참조 설정이 바뀌었어요. 현재 페이지를 다시 확인해 주세요.')
                    step['payload'] = request
                elif not image_request or not image_request.get('reference_ticket'):
                    raise ValueError('참조 이미지와 추가 비용을 먼저 확인해 주세요.')
                else:
                    step['payload'] = {k: image_request[k] for k in
                        ('image_key_id','anlas_confirmed','reference_ticket','seed') if k in image_request}
            if step and step.get('job_id'):
                job = self.app.get_job(step['job_id'])
                while job.get('retry_job_id'):
                    job = self.app.get_job(job['retry_job_id'])
                if (job['status'] in ('failed', 'interrupted') and job['kind'] == 'render' and
                        project and any(p['id'] == job['target_id'] and rendered(p) for p in project['pages'])):
                    # The user completed this page manually, possibly after an Anlas prompt.
                    run.update(step=None, current_job_id=None, last_project_sha256=digest(project))
                elif job['status'] in ('failed', 'interrupted'):
                    # This explicit resume permits one attempt even for an image failure.
                    step['attempt_offset'] = sum(j.get('auto_run_id') == rid and j.get('auto_step_key') == step['key'] for j in self.app.jobs.values())
                    options = {}
                    if job['kind'] == 'render' and image_request:
                        options = {k: image_request[k] for k in
                            ('image_key_id','anlas_confirmed','reference_ticket','reference_seed') if k in image_request}
                    result = self.app.retry(job['id'], auto_run_id=rid, **options)
                    step['job_id'] = result['job_id']
                    step.update(retries=1, restarted=False)
                    run['current_job_id'] = result['job_id']
                else:
                    step['job_id'] = job['id']
            if approval:
                self.reference_approvals[rid] = approval
            run.update(status='running', pause_requested=False, message='저장한 단계부터 이어가고 있어요.')
            self.persist(run)
            self.launch(run)
            return self.public(run)

    def queue(self, run, kind, payload, target=None):
        if kind == 'expand' and 'generation_options' in run:
            payload = dict(payload, generation_options=copy.deepcopy(run['generation_options']))
        run['sequence'] += 1
        # Bounded accepted steps; each failed text step gets at most one automatic retry.
        if run['sequence'] > run['max_pages'] * (2 * run['panels_per_page'] + 2) + 6:
            raise ValueError('자동 요청 한도에 도달했어요. 현재 결과와 판단을 확인해 주세요.')
        run['step'] = dict(key=str(run['sequence']), kind=kind, payload=payload,
                           target=target, job_id=None, retries=0)
        self.persist(run)

    def plan(self, run, project):
        if project is None:
            return self.queue(run, 'create', run['brief'])
        pages, panels = project['pages'], project['panels']
        assigned = {cid for page in pages for cid in page['panel_ids']}
        pending = [p['id'] for p in panels if p['id'] not in assigned]
        page_key = str(len(pages))
        targets = run.setdefault('page_targets', {})
        if page_key not in targets:
            targets[page_key] = random.randint(run.get('min_panels_per_page', run['panels_per_page']), run.get('max_panels_per_page', run['panels_per_page']))
            self.persist(run)
        per_page = targets[page_key]
        if pending and (len(pending) >= per_page or run['stop']):
            if len(pages) >= run['max_pages']:
                raise ValueError('소폭 조정 가능한 최대 페이지에 도달했어요. 남은 컷을 확인해 주세요.')
            layout = run['decisions'][-1]['layout'] if run['decisions'] else 'auto'
            return self.queue(run, 'compose', dict(panel_ids=pending[:per_page], layout=layout))
        if run['render_images']:
            missing = next((p for p in pages if not rendered(p)), None)
            if missing:
                request, items = None, []
                approval = self.reference_approvals.get(run['id'])
                if any(c.get('references') for c in project.get('characters_ko', [])):
                    from .iterative_comic_render import build_settings
                    from .reference_cost import candidates
                    items = candidates(project, build_settings(project, missing)[1])
                    if items and approval:
                        request = approval.authorize(self.app.workbench, project, missing)
                self.queue(run, 'render', request or {}, missing['id'])
                if items and not request:
                    from .character_references import MAX_REFERENCES
                    run['step'].update(confirm_references=True,
                        reference_offer=not approval and len(items) <= MAX_REFERENCES)
                    run.update(status='paused', message='참조 이미지와 추가 Anlas를 확인한 후 진행합니다.')
                    self.persist(run)
                return
        if run['stop']:
            self.reference_approvals.pop(run['id'], None)
            run.update(status='complete', message='이야기와 페이지 생성을 마쳤어요.' if run['render_images'] else '이야기와 페이지 구성을 마쳤어요.',
                adjusted_target_pages=len(pages), current_job_id=None)
            self.persist(run)
            return
        request = dict(target_pages=run['target_pages'], panels_per_page=per_page,
            completed_pages=len(pages), current_page_slots=max(1, per_page - len(pending)),
            remaining_pages=max(0, run['target_pages'] - len(pages)),
            min_pages=run['min_pages'], max_pages=run['max_pages'], page_number=len(pages) + 1,
            is_last_request=(run['max_pages'] - len(pages)) * per_page - len(pending) <= 2,
            last_decisions=run['decisions'][-8:])
        choice = _dialogue_choice(run)
        if choice:
            request['dialogue'] = choice
        self.queue(run, 'direct', request)

    def accepted(self, run, job):
        project = self.app.workbench.load(run['project_id'])
        run.update(last_project_sha256=digest(project), step=None, current_job_id=None)
        if job.get('result_project_sha256') and job['result_project_sha256'] != digest(project):
            run.update(stop=False, message='수정한 이야기를 기준으로 다음 컷을 다시 판단해요.')
            self.persist(run)
            return
        if job['kind'] == 'direct':
            decision = copy.deepcopy(project['auto_decision'])
            run['decisions'].append(decision)
            run.update(reason=decision['reason_ko'], reason_ko=decision['reason_ko'], stop=decision['should_end'])
            if not run['stop']:
                if len(project['pages']) >= run['max_pages']:
                    raise ValueError('최대 분량까지 만들었지만 결말 확인이 되지 않았어요. 현재 결과를 확인해 주세요.')
                instruction = writer_instruction(decision)
                # Keep the original editorial record and any already queued steps intact.
                choice = _dialogue_choice(run)
                # A two-shot suggestion to include speech may need one silent
                # reaction. Only the user's explicit choice binds every shot.
                modern = prompt_version(run.get('generation_options')) == 'v2'
                dialogue = choice or ('auto' if modern and decision['count'] == 2 and decision['dialogue'] == 'with'
                                      else decision['dialogue'])
                intent = decision['intent']
                if not choice and dialogue != decision['dialogue']:
                    instruction += '\nUse a brief spoken line where it matters. The other shot may be silent.'
                if choice == 'none' and (decision['dialogue'] != 'none' or intent == 'dialogue'):
                    if intent == 'dialogue':
                        intent = 'story'
                    instruction += '\nThe user requires silence. Convey any exchange through visible gestures and reactions only.'
                elif choice == 'with' and decision['dialogue'] != 'with':
                    instruction += '\nThe user requires one brief line from a visible speaker in each new panel, including any quiet reaction.'
                self.queue(run, 'expand', dict(anchor_id=project['panels'][-1]['id'], position='after',
                    intent=intent, dialogue=dialogue, count=decision['count'],
                    instruction=instruction))
        self.persist(run)

    def loop(self, rid):
        try:
            while True:
                with self.app.lock:
                    run = self.get(rid)
                    if run['status'] != 'running':
                        return
                    step = run.get('step')
                    if step and step.get('job_id'):
                        job = self.app.get_job(step['job_id'])
                        while job.get('retry_job_id'):
                            job = self.app.get_job(job['retry_job_id'])
                            step['job_id'] = job['id']
                        run['current_job_id'] = job['id']
                        if job['status'] == 'complete':
                            self.accepted(run, job)
                            continue
                        if job['status'] in ('failed', 'interrupted'):
                            if run['pause_requested']:
                                run.update(status='paused', pause_requested=False, message='실패 결과를 보존하고 일시정지했어요.')
                                self.persist(run)
                                return
                            if job['kind'] in ('render', 'studio_render'):
                                detail = job.get('diagnostic', {}).get('detail') if job.get('error_type') == 'InterruptedError' else None
                                run.update(status='failed', pause_requested=False,
                                    message=(detail or job['message']) + ' 그림을 자동으로 다시 요청하지 않았어요. 결과와 사용량을 확인한 뒤 이어서 진행하거나 해당 페이지를 직접 생성해 주세요.')
                                self.persist(run)
                                return
                            # Repeating an identical request immediately under an
                            # account limit cannot repair a story or its translation.
                            if job.get('diagnostic', {}).get('report', {}).get('http_status') == 429:
                                run.update(status='failed', pause_requested=False, message=job['message'] +
                                    ' 완료한 단계는 보존했어요. 잠시 뒤 ‘이어서 진행’을 누르면 이 단계부터 다시 요청해요.')
                                self.persist(run)
                                return
                            public = self.app.public_job(job)
                            # A retry of the final translation must never regenerate the accepted story.
                            # Use persisted ancestry so an earlier stage's retry doesn't consume this one.
                            previous = self.app.jobs.get(job.get('retry_of'), {})
                            translation_retry = (previous.get('stage') == 'output_translation'
                                                 and previous.get('operation_id') == job.get('operation_id'))
                            if job.get('stage') == 'output_translation' or translation_retry:
                                restart = False
                                can_retry = public['retryable'] and not translation_retry
                                guidance = ' 영어 원문을 보존했어요. ' + (public.get('retry_conflict') or
                                    '‘이어서 진행’을 누르면 실패한 번역 단계부터 재개합니다.')
                            else:
                                attempts = sum(j.get('auto_run_id') == rid and j.get('auto_step_key') == step['key'] for j in self.app.jobs.values()) - step.get('attempt_offset', 0)
                                restart = step.get('retries', 0) >= 1 or not public['retryable']
                                can_retry = (attempts < 3 and not step.get('restarted')
                                             and public['restartable' if restart else 'retryable'])
                                guidance = ' 자동 복구로 해결하지 못했어요. 최근 작업의 오류 안내와 문의용 정보를 확인해 주세요.'
                            if can_retry:
                                result = self.app.retry(job['id'], auto_run_id=rid, automatic=True, restart=restart)
                                step.update(job_id=result['job_id'], retries=step.get('retries', 0) + 1, restarted=restart)
                                run.update(current_job_id=result['job_id'], message='이번 요청을 처음부터 한 번 다시 생성하고 있어요. 완료된 페이지는 유지합니다.' if restart else '실패 단계만 한 번 자동 재시도하고 있어요.')
                                self.persist(run)
                            else:
                                run.update(status='failed', pause_requested=False, message=job['message'] + guidance)
                                self.persist(run)
                                return
                        elif not run['pause_requested'] and run['message'] != job['message']:
                            run['message'] = job['message']
                            self.persist(run)
                    else:
                        if run['pause_requested']:
                            run.update(status='paused', pause_requested=False, message='일시정지했어요. 저장된 결과부터 재개할 수 있어요.')
                            self.persist(run)
                            return
                        if not step:
                            project = disk_project(self.app.workbench, run['project_id'])
                            if digest(project) != run['last_project_sha256']:
                                raise ValueError('자동 진행 중 작품이 바뀌었어요. 저장된 내용을 확인해 주세요.')
                            self.plan(run, project)
                            continue
                        result = self.app.job(step['kind'], step['payload'], run['project_id'], step['target'],
                                              auto_run_id=rid, auto_step_key=step['key'])
                        step['job_id'] = result['job_id']
                        run['current_job_id'] = result['job_id']
                        self.persist(run)
                time.sleep(.2)
        except Exception as exc:
            with self.app.lock:
                run = self.get(rid)
                run.update(status='failed', pause_requested=False,
                           message=str(exc) if isinstance(exc, (ValueError, FileNotFoundError)) else '자동 진행을 중단했어요. 완료 결과와 원문은 보존했어요.')
                self.persist(run)
