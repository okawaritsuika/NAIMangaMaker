"""Exercise reference pricing, authorization and the actual renderer with offline responses."""
import base64
from email import policy
from email.parser import BytesParser
import hashlib
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image

from engine import character_references, image_cost, image_studio, reference_cost
from engine.iterative_comic import read
from engine.iterative_comic_server import App
from engine.iterative_page_rendering import render_project_page
from test_render_metadata import png_bytes, response_zip
from test_story_fixture import DemoWorkbench


class ReferenceGenerationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(reference_cost, '_tickets', {}))
        self.network = self.enterContext(patch('urllib.request.urlopen', side_effect=self.respond))
        self.account = dict(active=True, tier=3, remaining_percent=92)
        self.subscription = self.enterContext(patch('engine.image_cost.subscription', return_value=self.account))
        self.sent = []
        self.key = 'offline-only-key'
        self.wb = DemoWorkbench(Path(temp.name))
        self.wb.image_key_provider = lambda: self.key
        self.face = self.reference('red', 'character')
        self.coat = self.reference('blue', 'outfit')
        story = self.wb.create(dict(seed='Tend a garden', count=2, dialogue='none'))
        self.pid = story['id']
        self.project = self.wb.page(self.pid, dict(panel_ids=[row['id'] for row in story['panels']]))
        page = self.project['pages'][0]
        self.gid = page['id']
        page.update(width=256, height=256, seed=53, image_settings=dict(steps=23))
        self.project['characters_ko'][0]['references'] = [self.face]
        self.project['cast']['actor2'] = dict(name='Robin', appearance=['adult', 'long hair'])
        self.project['characters_ko'].append(dict(id='actor2', name='로빈', references=[self.coat]))
        self.wb.commit(self.project)

    def reference(self, color, kind):
        buf = io.BytesIO()
        Image.new('RGB', (24, 24), color).save(buf, format='PNG')
        data = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
        return dict(id=character_references.store_image(self.wb.directory, data), type=kind, enabled=True)

    def respond(self, request, **kwargs):
        self.assertEqual(request.full_url, 'https://image.novelai.net/ai/generate-image')
        self.assertEqual(request.get_header('Authorization'), 'Bearer ' + self.key)
        content_type = request.get_header('Content-type')
        if content_type == 'application/json':
            body, images = json.loads(request.data), {}
        else:
            message = BytesParser(policy=policy.default).parsebytes(
                f'Content-Type: {content_type}\r\n\r\n'.encode() + request.data)
            self.assertEqual(message.get_content_type(), 'multipart/form-data')
            images = {p.get_param('name', header='Content-Disposition'): p.get_payload(decode=True)
                      for p in message.iter_parts()}
            body = json.loads(images.pop('request'))
        self.sent.append((body, images))
        actual = dict(body['parameters'], prompt=body['input'])
        actual['uc'] = actual.pop('negative_prompt')
        return io.BytesIO(response_zip(png_bytes(body['parameters'], actual)))

    def quote(self, **data):
        current = self.wb.preview_prompt(self.pid, self.gid)
        current.update(data.get('image_settings', {}))
        base = image_cost.assess(current, self.account)
        return reference_cost.quote(self.wb, self.wb.load(self.pid), self.gid, data, self.key, base)

    @staticmethod
    def approved(quote, **extra):
        return dict(reference_ticket=quote['reference_ticket'], seed=quote['reference_seed'],
                    anlas_confirmed=True, **extra)

    def render(self, data):
        result = render_project_page(self.wb, self.pid, self.gid, payload=data)
        return result['pages'][0]['renders'][-1]

    def both_visible(self):
        self.project['panels'][0]['camera']['subjects'].append('actor2')
        self.wb.commit(self.project)

    def wait_job(self, app, result):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with app.lock:
                job = app.get_job(result['job_id'])
                if job['status'] in ('complete', 'failed') and self.pid not in app.active:
                    return job
            time.sleep(.01)
        self.fail('Offline reference render did not settle')

    def test_auto_legacy_run_without_budget_does_not_reuse_one_page_approval(self):
        from engine.iterative_comic import identity
        import copy
        second = copy.deepcopy(self.project['pages'][0])
        second['id'] = identity('g')
        self.project['pages'].append(second)
        self.wb.commit(self.project)
        app = App(self.wb)
        self.addCleanup(app.pool.shutdown)
        rid = app.auto.start(dict(project_id=self.pid, target_pages=2, panels_per_page=2,
                                  render_images=True))['run_id']
        for i, gid in enumerate([self.gid, second['id']]):
            app.auto.threads[rid].join(8)
            public = app.auto.public(app.auto.get(rid))
            self.assertEqual('paused', public['status'], public['message'])
            self.assertEqual(gid, public['reference_page_id'])
            self.assertEqual(i, len(self.sent))
            with self.assertRaises(ValueError):
                app.auto.resume(rid, dict(anlas_confirmed=True))
            self.assertEqual(i, len(self.sent))
            self.gid = gid
            if i == 0:
                app.auto.resume(rid, self.approved(self.quote()))

    def _prepared_book(self):
        from engine.iterative_comic import identity
        import copy
        page = self.project['pages'][0]
        p1,p2 = self.project['panels']
        p2['camera']['subjects'] = ['actor2']
        still = copy.deepcopy(p1)
        still.update(id=identity('c'),actor=None,description='A flowerpot.',visual_states={},dialogues=[],dialogues_ko=[])
        still['camera']['subjects'] = []
        self.project['panels'].append(still)
        page['panel_ids'] = [p1['id']]
        for panel in (still, p2):
            self.project['pages'].append(dict(copy.deepcopy(page), id=identity('g'), panel_ids=[panel['id']]))
        self.wb.commit(self.project)
        self.accounts = {hashlib.sha256(self.key.encode()).hexdigest()}
        self.budget = dict(unit=5,max_pages=4,max_anlas=40)
        self.start = dict(project_id=self.pid,target_pages=3,panels_per_page=1,render_images=True)
        app = App(self.wb)
        self.addCleanup(app.pool.shutdown)
        return app

    def test_auto_one_approval_for_three_pages_sends_only_current_actors(self):
        app = self._prepared_book()
        with app.lock:
            rid = app.auto.start(dict(self.start,reference_approval=self.budget),
                                 reference_accounts=self.accounts)['run_id']
            app.auto.get(rid)['stop'] = True
        app.auto.threads[rid].join(10)
        state = app.auto.public(app.auto.get(rid))
        self.assertEqual(state['status'],'complete',state['message'])
        self.assertNotIn(rid,app.auto.reference_approvals)
        self.assertEqual([len(images) for _,images in self.sent],[1,0,1])
        captions = [b['parameters']['director_reference_descriptions'][0]['caption']['base_caption']
                    for b,images in self.sent if images]
        self.assertEqual(captions,['character','costume'])
        self.assertEqual(sum(p['renders'][-1].get('reference_anlas',0)
                             for p in self.wb.load(self.pid)['pages']),10)

    def test_legacy_auto_can_approve_rest_in_one_step(self):
        app = self._prepared_book()
        rid = app.auto.start(self.start)['run_id']
        app.auto.threads[rid].join(5)
        self.assertTrue(app.auto.public(app.auto.get(rid))['reference_offer'])
        self.assertFalse(self.sent)
        with app.lock:
            app.auto.get(rid)['stop'] = True
            app.auto.resume(rid,dict(reference_approval=self.budget),reference_accounts=self.accounts)
        app.auto.threads[rid].join(10)
        self.assertEqual(app.auto.get(rid)['status'],'complete',app.auto.get(rid)['message'])
        self.assertEqual([len(images) for _,images in self.sent],[1,0,1])

    def test_auto_cap_cannot_expand_or_cover_new_links_repeats_or_unapproved_keys(self):
        app = self._prepared_book()
        for invalid in (True,dict(self.budget,max_anlas=45),dict(self.budget,max_pages=5),dict(self.budget,unit=0)):
            with self.assertRaises(ValueError):
                app.auto.start(dict(self.start,reference_approval=invalid),reference_accounts=self.accounts)
        self.assertFalse(app.auto.runs)
        run = dict(self.start,max_pages=4)
        approval = reference_cost.AutoApproval(run,self.project['characters_ko'],self.budget,self.accounts)
        page = self.project['pages'][0]
        actor = self.project['characters_ko'][0]
        actor['references'] = [dict(self.face,strength=2)]
        self.assertIsNone(approval.authorize(self.wb,self.project,page))
        actor['references'] = [self.face]
        request = approval.authorize(self.wb,self.project,page)
        self.assertIsNone(approval.authorize(self.wb,self.project,page))
        self.assertEqual(approval.remaining,35)
        self.wb.image_key_provider = lambda: 'other-account'
        with self.assertRaises(ValueError):
            self.render(request)
        self.assertFalse(self.sent)

    def test_auto_free_base_becoming_paid_stops_before_post(self):
        app = self._prepared_book()
        self.account['tier'] = 1
        rid = app.auto.start(dict(self.start,reference_approval=self.budget),
                             reference_accounts=self.accounts)['run_id']
        app.auto.threads[rid].join(6)
        status = app.auto.public(app.auto.get(rid))
        self.assertEqual(status['status'],'failed')
        self.assertIn('image_retry_id', status)
        self.assertFalse(self.sent)

    def test_resume_excludes_rendered_pages_from_approval_and_never_resends_them(self):
        app = self._prepared_book()
        self.render(self.approved(self.quote()))
        rid = app.auto.start(self.start)['run_id']
        app.auto.threads[rid].join(7)
        public = app.auto.public(app.auto.get(rid))
        self.assertTrue(public['reference_offer'])
        self.assertEqual(public['progress']['rendered_pages'], 2)
        with self.assertRaises(ValueError):
            app.auto.resume(rid,dict(reference_approval=self.budget),reference_accounts=self.accounts)
        with app.lock:
            app.auto.get(rid)['stop'] = True
            app.auto.resume(rid,dict(reference_approval=dict(self.budget,max_anlas=20)),
                            reference_accounts=self.accounts)
        app.auto.threads[rid].join(7)
        self.assertEqual(app.auto.get(rid)['status'],'complete',app.auto.get(rid)['message'])
        self.assertEqual([len(images) for _,images in self.sent],[1,0,1])

    def test_image_account_snapshot_does_not_probe_or_spend_a_balanced_turn(self):
        from key_store import KeyStore
        store = KeyStore(self.wb.directory/'fake-keys.json',probe=lambda _: {},encrypt=lambda _: 'fixture')
        a = store.add('A','fixture-account-a')['keys'][0]['id']
        b = store.add('B','fixture-account-b')['keys'][1]['id']
        store.probe = lambda _: self.fail('Approval may not refresh an account')
        keys = {hashlib.sha256(value.encode()).hexdigest() for value in ('fixture-account-a','fixture-account-b')}
        self.assertEqual(store.image_fingerprints(),{hashlib.sha256(b'fixture-account-a').hexdigest()})
        store.select(dict(story=a,image=b),dict(mode='balanced',pool=[a,b]))
        self.assertEqual(store.image_fingerprints(),keys)
        self.assertEqual(store.image_turns,{})

    def test_charge_once_per_image_and_type_across_panels_and_actors(self):
        self.project['characters_ko'][0]['references'].append(dict(self.coat, enabled=False))
        self.project['characters_ko'][1]['references'] = [self.face, self.coat]
        self.wb.commit(self.project)
        first = self.quote()
        self.assertEqual(first['reference_anlas'], 5)
        self.assertEqual(first['exact_anlas'], 5)
        self.assertEqual(first['anlas_status'], 'paid')
        self.assertEqual(first['base_anlas_status'], 'free')
        self.assertTrue(first['requires_confirmation'])
        self.assertEqual([a['id'] for a in first['reference_items'][0]['actors']], ['actor1'])
        self.both_visible()
        quote = self.quote()
        self.assertEqual(quote['reference_anlas'], 10)
        self.assertEqual([a['id'] for a in quote['reference_items'][0]['actors']], ['actor1', 'actor2'])
        self.assertNotIn(self.key, json.dumps(quote))
        self.assertNotIn('base64', json.dumps(quote))
        self.network.assert_not_called()

    def test_visible_subject_wins_over_panel_owner_names_and_other_pages(self):
        panel = self.project['panels'][0]
        self.project['pages'][0]['panel_ids'] = [panel['id']]
        # The action's owner is offscreen. Its name, visual state and a separate
        # panel remain in the project, but only actor2 has a character prompt here.
        self.assertEqual(panel['actor'], 'actor1')
        panel['camera']['subjects'] = ['actor2']
        self.project['characters_ko'][1]['name'] = self.project['characters_ko'][0]['name']
        self.project['characters_ko'][0]['references'] = [dict(self.face, id='f' * 64)]
        self.wb.commit(self.project)
        estimate = self.quote()
        self.assertEqual(estimate['reference_anlas'], 5)
        self.assertEqual([item['id'] for item in estimate['reference_items']], [self.coat['id']])
        self.assertEqual(estimate['reference_items'][0]['actors'][0]['id'], 'actor2')
        self.render(self.approved(estimate))
        body, images = self.sent[0]
        self.assertEqual(set(images), {'director_ref_0'})
        captions = body['parameters']['director_reference_descriptions']
        self.assertEqual([c['caption']['base_caption'] for c in captions], ['costume'])

    def test_empty_scene_never_sends_a_reference_even_with_an_unassigned_link(self):
        for panel in self.project['panels']:
            panel.update(actor=None, description='A flowerpot on a table.', visual_states={},
                         dialogues=[], dialogues_ko=[])
            panel['camera']['subjects'] = []
        # A missing actor ID must never match a still-life prompt's null actor.
        self.project['characters_ko'].append(dict(id=None, name='Orphan', references=[self.face]))
        self.wb.commit(self.project)
        estimate = self.quote()
        self.assertNotIn('reference_ticket', estimate)
        self.assertFalse(estimate['requires_confirmation'])
        self.render({})
        body, images = self.sent[0]
        self.assertEqual(images, {})
        self.assertTrue(body['parameters']['v4_prompt']['caption']['char_captions'])
        self.assertFalse(any(k.startswith('director_reference') for k in body['parameters']))

    def test_removing_all_character_prompts_skips_even_active_references(self):
        self.both_visible()
        before = self.wb.preview_prompt(self.pid, self.gid)
        override = dict(prompt=before['prompt'], negative_prompt=before['negative_prompt'], characters=[])
        estimate = self.quote(prompt_overrides=override)
        self.assertNotIn('reference_ticket', estimate)
        self.assertFalse(estimate['requires_confirmation'])
        self.render(dict(prompt_overrides=override))
        body, images = self.sent[0]
        self.assertEqual(body['parameters']['v4_prompt']['caption']['char_captions'], [])
        self.assertEqual(images, {})
        self.assertFalse(any(k.startswith('director_reference') for k in body['parameters']))

    def test_v1_prompts_support_reference_approval_and_full_render(self):
        self.project['generation_options']['prompt_version'] = 'v1'
        self.wb.commit(self.project)
        preview = self.wb.preview_prompt(self.pid, self.gid)
        estimate = self.quote()
        result = self.render(self.approved(estimate))
        self.assertEqual(result['render_version'], 'style_first_v4')
        self.assertTrue(result['verified'])
        self.assertEqual(result['reference_anlas'], 5)
        self.assertEqual(self.sent[0][0]['input'], preview['prompt'])
        self.assertEqual(set(self.sent[0][1]), {'director_ref_0'})

    def test_approved_multipart_matches_quote_and_never_persists_attachment_bytes(self):
        self.both_visible()
        estimate = self.quote()
        data = self.approved(estimate)
        record = self.render(data)
        self.assertTrue(record['verified'])
        self.assertEqual(record['reference_anlas'], 10)
        self.assertEqual(record['references'], estimate['reference_selected'])
        body, images = self.sent[0]
        self.assertEqual(set(images), {'director_ref_0', 'director_ref_1'})
        params = body['parameters']
        self.assertEqual([r['caption']['base_caption'] for r in params['director_reference_descriptions']],
                         ['character', 'costume'])
        for item, color in zip(params['director_reference_images_cached'], [(255, 0, 0), (0, 0, 255)]):
            raw = images[item['data']]
            self.assertEqual(hashlib.sha256(raw).hexdigest(), item['cache_secret_key'])
            with Image.open(io.BytesIO(raw)) as image:
                self.assertEqual(image.getpixel((12, 12)), color)
        folder = self.wb.folder(self.pid) / record['folder']
        self.assertEqual(read(folder / 'allowance.json')['reference_anlas'], 10)
        self.assertEqual(read(folder / 'reference_manifest.json')['items'], estimate['reference_selected'])
        self.assertNotIn('director_reference_images', read(folder / 'request.json')['parameters'])
        attachments = list(images.values()) + [character_references.load_image(self.wb.directory, r['id'])
                                                for r in (self.face, self.coat)]
        for path in self.wb.folder(self.pid).rglob('*'):
            if path.is_file():
                saved = path.read_bytes()
                self.assertNotIn(self.key.encode(), saved, path)
                for raw in attachments:
                    self.assertNotIn(raw, saved, path)
                    self.assertNotIn(base64.b64encode(raw), saved, path)
        with self.assertRaises(ValueError):
            self.render(data)
        self.assertEqual(self.network.call_count, 1)

    def test_strength_in_quote_and_single_use_override_reaches_multipart_only_once(self):
        self.coat['strength'] = 2.43
        self.both_visible()
        initial = self.quote()
        self.assertEqual([row['strength'] for row in initial['reference_items']], [1, 2.43])
        choices = [dict(type='style', strength=0), 'character_style']
        estimate = self.quote(reference_basis=initial['reference_basis'], reference_choices=choices)
        self.assertTrue(estimate['requires_confirmation'])
        self.assertEqual(estimate['reference_anlas'], 10)
        self.assertEqual([row['strength'] for row in estimate['reference_selected']], [0, 2.43])
        # The server-side ticket holds the confirmed choices even if the response object changes.
        estimate['reference_selected'][0]['strength'] = 4
        record = self.render(self.approved(estimate))
        self.assertEqual([row['strength'] for row in record['references']], [0, 2.43])
        params = self.sent[0][0]['parameters']
        self.assertEqual(params['director_reference_strength_values'], [0, 2.43])
        self.assertEqual([r['caption']['base_caption'] for r in params['director_reference_descriptions']],
                         ['style', 'character&style'])
        manifest = read(self.wb.folder(self.pid) / record['folder'] / 'reference_manifest.json')
        self.assertEqual(manifest['parameters']['director_reference_strength_values'], [0, 2.43])
        self.assertEqual(self.quote()['reference_selected'], initial['reference_selected'])
        with self.assertRaises(ValueError):
            self.render(self.approved(estimate))
        self.assertEqual(self.network.call_count, 1)

    def test_shared_strength_conflicts_use_first_checked_row_and_reject_stale_ticket(self):
        self.face['strength'] = 0.5
        self.project['characters_ko'][0]['references'].append(dict(self.face, type='style', strength=2))
        self.project['characters_ko'][1]['references'] = [dict(self.face, strength=3)]
        self.both_visible()
        initial = self.quote()
        self.assertEqual(initial['reference_anlas'], 10)
        self.assertEqual(initial['reference_items'][0]['strength'], 0.5)
        self.assertEqual([a['strength'] for a in initial['reference_items'][0]['actors']], [0.5, 3])
        choices = [dict(type='style', strength=0.75), 'style']
        merged = self.quote(reference_choices=choices, reference_basis=initial['reference_basis'])
        self.assertEqual(merged['reference_anlas'], 5)
        self.assertEqual(merged['reference_selected'][0]['strength'], 0.75)
        self.assertEqual(len(merged['reference_selected'][0]['actors']), 2)
        single = self.quote(reference_choices=[None, 'style'])
        self.assertEqual(single['reference_selected'][0]['strength'], 2)
        self.project['characters_ko'][1]['references'][0]['strength'] = 4
        self.wb.commit(self.project)
        with self.assertRaises(ValueError):
            self.quote(reference_choices=choices, reference_basis=initial['reference_basis'])
        with self.assertRaises(ValueError):
            self.render(self.approved(merged))
        self.network.assert_not_called()

    def test_zero_strength_still_needs_paid_confirmation_and_invalid_choices_fail(self):
        for invalid in (dict(type='style'), dict(type='style', strength=True), dict(type='style', strength=5.01),
                        dict(type='style', strength=1, id=self.face['id']), dict(type='bad', strength=0)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.quote(reference_choices=[invalid])
        zero = self.quote(reference_choices=[dict(type='character', strength=0)])
        self.assertTrue(zero['requires_confirmation'])
        self.assertEqual(zero['reference_anlas'], 5)
        with self.assertRaises(ValueError):
            self.render(dict(reference_ticket=zero['reference_ticket'], seed=zero['reference_seed']))
        self.network.assert_not_called()

    def test_studio_excludes_deleted_actor_and_keeps_only_remaining_reference(self):
        self.both_visible()
        editor = image_studio.get(self.wb, self.pid, self.gid)
        prompt = editor['prompt']
        override = dict(prompt=prompt['prompt'], negative_prompt=prompt['negative_prompt'],
                        characters=[row for row in prompt['characters'] if row['actor'] == 'actor2'])
        data = dict(source_sha256=editor['source_sha256'], prompt_overrides=override, image_settings={})
        estimate = self.quote(is_studio=True, **data)
        self.assertEqual(estimate['reference_anlas'], 5)
        self.assertEqual([r['id'] for r in estimate['reference_selected']], [self.coat['id']])
        result = image_studio.render(self.wb, self.pid, self.gid, dict(data, **self.approved(estimate)))
        self.assertTrue(result['pages'][0]['renders'][-1]['studio_candidate'])
        params = self.sent[0][0]['parameters']
        self.assertEqual(len(params['v4_prompt']['caption']['char_captions']), 1)
        self.assertEqual(params['director_reference_descriptions'][0]['caption']['base_caption'], 'costume')

    def test_timeout_retry_cannot_reuse_approval_but_fresh_quote_works(self):
        app = App(self.wb)
        self.addCleanup(app.pool.shutdown)
        approved = self.approved(self.quote())
        self.network.side_effect = TimeoutError
        failed = self.wait_job(app, app.job('render', approved, self.pid, self.gid))
        self.assertEqual(failed['status'], 'failed')
        self.assertEqual(self.network.call_count, 1)
        self.assertNotIn('reference_ticket', app.public_job(failed))
        self.network.side_effect = self.respond
        rejected = self.wait_job(app, app.retry(failed['id']))
        self.assertEqual(rejected['status'], 'failed')
        self.assertNotIn('reference_ticket', rejected['payload'])
        self.assertEqual(self.network.call_count, 1)
        quote = self.quote(seed=approved['seed'])
        result = self.wait_job(app, app.retry(rejected['id'], image_key_id='offline',
            reference_ticket=quote['reference_ticket'], reference_seed=quote['reference_seed'], anlas_confirmed=True))
        self.assertEqual(result['status'], 'complete', result.get('message'))
        self.assertEqual(self.network.call_count, 2)
        self.assertEqual(len(self.sent[0][1]), 1)

    def test_recovering_saved_zip_does_not_charge_or_reload_the_reference(self):
        app = App(self.wb)
        self.addCleanup(app.pool.shutdown)
        approved = self.approved(self.quote())
        with patch('zipfile.ZipFile.read', side_effect=OSError('interrupted extraction')):
            failed = self.wait_job(app, app.job('render', approved, self.pid, self.gid))
        self.assertEqual(failed['status'], 'failed')
        self.assertTrue(app.public_job(failed)['saved_image_response'])
        with patch.object(self.wb, 'image_key_provider', side_effect=AssertionError('unexpected key lookup')), \
                patch.object(reference_cost, 'load_image', side_effect=AssertionError('unexpected reference read')):
            recovered = self.wait_job(app, app.retry(failed['id']))
        self.assertEqual(recovered['status'], 'complete', recovered.get('message'))
        self.assertEqual(self.network.call_count, 1)
        self.assertEqual(self.wb.load(self.pid)['pages'][0]['renders'][0]['reference_anlas'], 5)

    def test_same_file_different_types_requote_deduplicates_or_excludes(self):
        self.project['characters_ko'][0]['references'].append(dict(self.face, type='style'))
        self.wb.commit(self.project)
        initial = self.quote()
        self.assertEqual(initial['reference_anlas'], 10)
        edited = self.quote(reference_basis=initial['reference_basis'], reference_choices=['style', 'style'])
        self.assertEqual(edited['reference_anlas'], 5)
        self.assertEqual(edited['reference_selected'][0]['type'], 'style')
        excluded = self.quote(reference_basis=initial['reference_basis'], reference_choices=[None, None])
        self.assertFalse(excluded['requires_confirmation'])
        self.assertEqual(excluded['reference_anlas'], 0)
        self.render(dict(reference_ticket=excluded['reference_ticket'], seed=excluded['reference_seed']))
        self.assertEqual(self.sent[0][1], {})
        self.assertEqual(len(self.wb.load(self.pid)['characters_ko'][0]['references']), 2)

    def test_paid_base_and_blocked_account_never_look_free(self):
        paid = self.quote(image_settings={'steps': 30})
        self.assertTrue(paid['requires_confirmation'])
        self.assertEqual(paid['reference_anlas'], 5)
        self.assertIsNone(paid['exact_anlas'])
        self.account['remaining_percent'] = 4
        blocked = self.quote()
        self.assertFalse(blocked['can_generate'])
        self.assertNotIn('reference_ticket', blocked)
        self.network.assert_not_called()

    def test_missing_unconfirmed_expired_or_tampered_ticket_cannot_generate(self):
        with self.assertRaises(ValueError):
            self.render(dict(anlas_confirmed=True))
        for confirmed in (False, 1):
            approved = self.approved(self.quote())
            with self.assertRaises(ValueError):
                self.render(dict(approved, anlas_confirmed=confirmed))
            with self.assertRaises(ValueError):
                self.render(approved)
        approved = self.approved(self.quote())
        with patch('engine.reference_cost.time') as clock:
            clock.monotonic.return_value = float('inf')
            with self.assertRaises(ValueError):
                self.render(approved)
        for changes in (dict(reference_ticket='incorrect'), dict(seed=54), dict(image_settings={'steps': 24})):
            with self.assertRaises(ValueError):
                self.render(dict(self.approved(self.quote()), **changes))
        self.network.assert_not_called()

    def test_changed_actor_key_or_reference_blocks_before_sending(self):
        estimate = self.quote()
        self.both_visible()
        with self.assertRaises(ValueError):
            self.quote(reference_basis=estimate['reference_basis'], reference_choices=['style', 'style'])
        with self.assertRaises(ValueError):
            self.render(self.approved(estimate))
        approved = self.approved(self.quote())
        self.key = 'changed-offline-key'
        with self.assertRaises(ValueError):
            self.render(approved)
        approved = self.approved(self.quote())
        self.project['characters_ko'][0]['references'][0]['type'] = 'style'
        self.wb.commit(self.project)
        with self.assertRaises(ValueError):
            self.render(approved)
        self.network.assert_not_called()

    def test_missing_attachment_and_changed_base_price_require_new_approval(self):
        approved = self.approved(self.quote())
        self.account['tier'] = 1
        with self.assertRaises(InterruptedError):
            self.render(approved)
        self.account['tier'] = 3
        approved = self.approved(self.quote())
        self.project['characters_ko'][0]['references'] = [dict(self.face, id='f' * 64)]
        self.wb.commit(self.project)
        with self.assertRaises(ValueError):
            self.render(approved)
        with self.assertRaises(ValueError):
            self.render(self.approved(self.quote()))
        self.network.assert_not_called()

    def test_disabled_or_absent_references_preserve_plain_json_and_inpaint_has_no_ticket(self):
        inpaint = self.quote(is_inpaint=True)
        self.assertIn('reference_unavailable', inpaint)
        self.assertNotIn('reference_ticket', inpaint)
        for row in self.project['characters_ko']:
            for ref in row['references']:
                ref['enabled'] = False
        self.wb.commit(self.project)
        for has_disabled_refs in (True, False):
            if not has_disabled_refs:
                project = self.wb.load(self.pid)
                for row in project['characters_ko']:
                    row.pop('references')
                self.wb.commit(project)
            estimate = self.quote()
            self.assertFalse(estimate['requires_confirmation'])
            self.assertNotIn('reference_ticket', estimate)
            record = self.render({})
            body, images = self.sent[-1]
            self.assertEqual(images, {})
            self.assertFalse(any(k.startswith('director_reference') for k in body['parameters']))
            self.assertEqual(body, read(self.wb.folder(self.pid) / record['request_path']))
        self.assertEqual(self.network.call_count, 2)
