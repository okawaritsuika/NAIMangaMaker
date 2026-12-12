"""Regression checks for the automatically written page and translation retries."""
import copy
import json
import tempfile
import time
import unittest
from pathlib import Path

from engine import prompt_management
from engine.iterative_comic import read, save
from engine.iterative_comic_render import build_settings, STYLE_FIRST_RENDER_VERSION, payload
from engine.iterative_comic_server import App
from engine.iterative_page_rendering import _set_overrides
from test_story_fixture import DemoWorkbench


class PageDirection(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.wb = DemoWorkbench(Path(folder.name))
        project = self.wb.create(dict(seed='A quiet garden', count=2, dialogue='with'))
        self.project = self.wb.page(project['id'], dict(panel_ids=[p['id'] for p in project['panels']]))
        self.page = self.project['pages'][0]
        for p, text in zip(self.project['panels'], ['여기야!', '어디?']):
            p['dialogues_ko'] = [text]

    def test_reading_order_and_legacy_recovery(self):
        settings, audit = build_settings(self.project, self.page)
        request = payload(settings)
        self.assertTrue(audit['page_global_text_block'])
        self.assertTrue(request['input'].endswith(' Text: 여기야!\n\n어디?'))
        captions = request['parameters']['v4_prompt']['caption']
        self.assertEqual(request['input'], captions['base_caption'])
        self.assertNotIn('comic, 2 panels', request['input'])
        for row, side in zip(captions['char_captions'], ['top', 'bottom']):
            self.assertIn(side + ' full-width panel', row['char_caption'])
        previous, old = build_settings(self.project, self.page, render_version=STYLE_FIRST_RENDER_VERSION)
        self.assertNotIn(' Text: ', previous['prompt'])
        self.assertIn('comic, 2 panels', previous['prompt'])
        self.assertFalse(old['page_global_text_block'])
        self.assertEqual(old['prompt_source_sha256'], audit['prompt_source_sha256'])

    def test_sequential_speaker_deletion_and_manual_base(self):
        def remove_first(custom=None):
            self.wb.commit(self.project)
            view = self.wb.preview_prompt(self.project['id'], self.page['id'])
            _set_overrides(self.project, self.page, dict(prompt=custom or view['prompt'],
                negative_prompt=view['negative_prompt'], characters=view['characters'][1:]))
            return build_settings(self.project, self.page)[0]['prompt']
        one = remove_first()
        self.assertNotIn('여기야!', one)
        self.assertTrue(one.endswith(' Text: 어디?'))
        self.assertNotIn(' Text: ', remove_first())
        _set_overrides(self.project, self.page, None)
        self.assertEqual('Custom. Text: 직접 편집', remove_first('Custom. Text: 직접 편집'))

    def test_silent_grid_positions_and_monochrome(self):
        panels = self.project['panels']
        panels.extend([dict(copy.deepcopy(p), id='c' + str(i)) for i, p in enumerate(panels[:])])
        for p in panels:
            p['dialogues_ko'] = []
        self.page.update(layout='top', panel_ids=[p['id'] for p in panels],
                         image_settings=dict(color_mode='monochrome'))
        settings, _ = build_settings(self.project, self.page)
        self.assertNotIn(', color,', settings['prompt'])
        self.assertIn('screentone', settings['prompt'])
        self.assertNotIn(' Text: ', settings['prompt'])
        rows = settings['v4_prompt']['caption']['char_captions']
        for row, position in zip(rows, ['top full-width', 'middle left', 'middle right', 'bottom full-width']):
            self.assertIn(position + ' panel', row['char_caption'])
        self.page['image_settings']['style_prompt'] = 'custom ink'
        self.assertIn('custom ink', build_settings(self.project, self.page)[0]['prompt'])

    def test_new_guidance_respects_pinned_and_custom_requests(self):
        path = self.wb.directory / 'example'
        base = dict(model='xialong-v1', messages=[dict(role='system', content='System'),
                                                  dict(role='user', content='Write panels.')])
        request = prompt_management.prepare_request(self.wb, path, 'story', base)
        self.assertIn('screen left to right', request['messages'][-1]['content'])
        self.assertEqual(base, read(path / 'story_prompt_profile.json')['base_request'])
        save(path / 'story_request.json', request)
        save(self.wb.directory / '_settings' / 'prompt_profiles.json',
             dict(version=prompt_management.VERSION, revision=1, profiles={'story': dict(before_task='My custom guide')}))
        self.assertEqual(request, prompt_management.prepare_request(self.wb, path, 'story', base))
        fresh = prompt_management.prepare_request(self.wb, path / 'fresh', 'story', base)
        self.assertEqual('My custom guide\n\nWrite panels.', fresh['messages'][-1]['content'])


class PartialResults(unittest.TestCase):
    def test_failed_display_translation_keeps_accepted_cuts_and_stops_after_one_retry(self):
        class Interrupted(DemoWorkbench):
            def reply(self, folder, name, task):
                if name == 'output_translation':
                    raise json.JSONDecodeError('incomplete output', '{', 1)
                return super().reply(folder, name, task)

        with tempfile.TemporaryDirectory() as folder:
            app = App(Interrupted(folder))
            try:
                first = app.job('create', dict(seed='A garden', count=2, dialogue='with'))['job_id']
                for _ in range(500):
                    with app.lock:
                        jid = app.get_job(first).get('retry_job_id')
                        if jid and app.get_job(jid)['status'] == 'failed' and not app.get_job(jid)['automatic_retry_pending']:
                            break
                    time.sleep(.01)
                else:
                    self.fail('The failed translation did not settle')
                self.assertEqual(2, len(app.jobs))
                saved = app.get_job(jid)
                self.assertFalse(saved['restart'])
                self.assertEqual(saved['operation_id'], app.get_job(first)['operation_id'])
                self.assertTrue(app.public_job(saved)['raw']['available'])
                self.assertTrue(app.public_job(saved)['retryable'])
                response = app.response(jid)
                self.assertEqual(2, len(response['accepted_panels']))
                self.assertIn('The garden looks lovely.', response['display_text'])
                self.assertNotIn('accepted_panels', app.public_job(saved))
                self.assertFalse((app.workbench.folder(saved['project_id']) / 'project.json').exists())
                self.assertEqual(1, sum(c['stage'] == 'story' for c in app.workbench.demo_calls))
            finally:
                app.pool.shutdown(wait=True)
