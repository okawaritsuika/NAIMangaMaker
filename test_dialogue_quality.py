"""Offline regressions for automatic dialogue choices and full Korean translation."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.iterative_comic import read
from engine.iterative_comic_server import App
from engine.translation_modes import state_summary
from engine_bridge import RemoteApp
from test_story_fixture import DemoWorkbench


class AutoDialogueTests(unittest.TestCase):
    def test_story_choice_survives_director_disagreement_and_restart(self):
        class ContraryDirector(DemoWorkbench):
            def reply(self, folder, name, task):
                reply = super().reply(folder, name, task)
                if name == 'director' and reply['action'] != 'stop':
                    reply.update(dialogue=proposal, intent='dialogue' if proposal == 'with' else 'action')
                return reply

        for choice, proposal, expected in [('none', 'with', 0), ('with', 'none', 1), ('auto', 'none', 0)]:
            with self.subTest(choice=choice), tempfile.TemporaryDirectory() as folder:
                app = App(ContraryDirector(folder))
                try:
                    with patch.object(app.auto, 'launch'):
                        rid = app.auto.start(dict(target_pages=1, panels_per_page=3, render_images=False,
                            brief=dict(seed='A gardener plants flowers', dialogue=choice)))['run_id']
                finally:
                    app.pool.shutdown()
                resumed = App(ContraryDirector(folder))
                try:
                    resumed.auto.resume(rid)
                    resumed.auto.threads[rid].join(10)
                    run = resumed.auto.get(rid)
                    self.assertEqual('complete', run['status'], run.get('message'))
                    project = resumed.workbench.load(run['project_id'])
                    self.assertEqual(3, len(project['panels']))
                    self.assertEqual(proposal, run['decisions'][0]['dialogue'])
                    direct = [job['payload'] for job in resumed.jobs.values() if job['kind'] == 'direct']
                    self.assertTrue(direct)
                    for request in direct:
                        if choice == 'auto':
                            self.assertNotIn('dialogue', request)
                        else:
                            self.assertEqual(choice, request['dialogue'])
                    last = project['panels'][-1]
                    self.assertEqual(expected, len(last['dialogues']))
                    self.assertEqual(expected, len(last['dialogues_ko']))
                    if choice == 'none':
                        self.assertNotEqual('dialogue', last['origin']['intent'])
                finally:
                    resumed.pool.shutdown()


class AutoTranslationRecoveryTests(unittest.TestCase):
    def test_terminal_job_and_project_availability_are_published_together(self):
        for expected in ('complete', 'failed'):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as folder:
                app = RemoteApp(DemoWorkbench(folder))
                lock, premature = app.lock, []

                class ObservedLock:
                    def __enter__(self):
                        lock.acquire()

                    def __exit__(self, *args):
                        # A waiting story or auto run can read the job at each unlock.
                        try:
                            for job in app.jobs.values():
                                if job['status'] in ('complete', 'failed') and job['project_id'] in app.active:
                                    premature.append(job['status'])
                        finally:
                            lock.release()

                app.lock = ObservedLock()
                if expected == 'failed':
                    app.workbench.reply = unittest.mock.Mock(side_effect=ValueError('Offline failure'))
                with app.pool:
                    jid = app.job('create', dict(seed='A gardener plants flowers', count=1))['job_id']
                self.assertEqual(expected, app.get_job(jid)['status'])
                self.assertEqual([], premature)

    def test_translation_failure_never_restarts_story_in_either_run_type(self):
        class FailingTranslation(DemoWorkbench):
            def reply(self, folder, name, task):
                result = super().reply(folder, name, task)
                if name == 'output_translation' and self.fail and (folder / 'before.json').exists() == expanding:
                    result['panels'][0]['dialogues_ko'] = [' ']
                return result

        for group, expanding in [('starts', True), ('auto', False)]:
            with self.subTest(group=group), tempfile.TemporaryDirectory() as folder:
                app = RemoteApp(FailingTranslation(folder))
                app.workbench.fail = True
                try:
                    manager = getattr(app, group)
                    brief = dict(seed='A gardener plants flowers', count=3, dialogue='with')
                    payload = brief if expanding else dict(brief=brief, target_pages=1,
                                                           panels_per_page=3, render_images=False)
                    rid = manager.start(payload)['run_id']
                    manager.threads[rid].join(10)
                    failed = manager.get(rid)
                    self.assertEqual('failed', failed['status'], failed['message'])
                    self.assertIn('이어서 진행', failed['message'])
                    attempts = [job for job in app.jobs.values() if job['status'] == 'failed']
                    self.assertEqual(2, len(attempts))
                    self.assertTrue(all(job['stage'] == 'output_translation' and not job['restart']
                                        for job in attempts))
                    pid = failed['project_id']
                    operation = attempts[0]['operation_id']
                    self.assertEqual(operation, attempts[1]['operation_id'])
                    base = app.workbench.folder(pid) / 'operations' / operation
                    accepted = read(base / 'accepted_english.json')
                    original = (base / 'story' / 'story.txt').read_bytes()
                    self.assertTrue(accepted)
                finally:
                    app.pool.shutdown()

                resumed = RemoteApp(FailingTranslation(folder))
                resumed.workbench.fail = True
                try:
                    manager = getattr(resumed, group)
                    manager.resume(rid)
                    manager.threads[rid].join(10)
                    self.assertEqual('failed', manager.get(rid)['status'])
                    self.assertEqual(['output_translation'], [c['stage'] for c in resumed.workbench.demo_calls])
                    resumed.workbench.fail = False
                    manager.resume(rid)
                    manager.threads[rid].join(10)
                    run = manager.get(rid)
                    self.assertEqual('complete', run['status'], run['message'])
                    final = resumed.workbench.load(pid)
                    self.assertEqual(3, len(final['panels']))
                    for before in accepted:
                        after = next(p for p in final['panels'] if p['id'] == before['id'])
                        self.assertEqual(before, {key: after[key] for key in before})
                    self.assertEqual(original, (base / 'story' / 'story.txt').read_bytes())
                    self.assertFalse(any(job['restart'] for job in resumed.jobs.values()))
                finally:
                    resumed.pool.shutdown()

    def test_earlier_stage_retry_does_not_consume_the_translation_retry(self):
        class SeparateFailures(DemoWorkbench):
            def reply(self, folder, name, task):
                if name in ('state_resolution', 'output_translation') and sum(
                        c['stage'] == name for c in self.demo_calls) == 1:
                    raise ValueError('Temporary offline failure')
                return super().reply(folder, name, task)

        with tempfile.TemporaryDirectory() as folder:
            app = RemoteApp(SeparateFailures(folder))
            try:
                rid = app.start_story(dict(seed='A gardener plants flowers', count=2, dialogue='with'))['run_id']
                app.starts.threads[rid].join(10)
                run = app.starts.get(rid)
                self.assertEqual('complete', run['status'], run['message'])
                self.assertEqual(1, len({job['operation_id'] for job in app.jobs.values()}))
                stages = [c['stage'] for c in app.workbench.demo_calls]
                self.assertEqual(1, stages.count('story'))
                self.assertEqual(2, stages.count('output_translation'))
            finally:
                app.pool.shutdown()


class KoreanTranslationTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.wb = DemoWorkbench(self.folder)
        self.project = self.wb.create(dict(seed='A gardener plants flowers', count=2, dialogue='with'))

    def translate(self, response):
        with patch.object(self.wb, 'call', return_value=response):
            self.wb.korean(self.folder, self.project, self.project['panels'], include_cast=True)

    def response(self, lines):
        return dict(panels=[dict(id=p['id'], dialogues_ko=['첫 줄'] if i == 0 else lines)
                            for i, p in enumerate(self.project['panels'])])

    def test_malformed_or_blank_lines_leave_existing_panels_untouched(self):
        before = copy.deepcopy(self.project)
        for value in (None, 42, {'text': '다 됐어!'}, [None], [''], ['   '], '', '[" "]', [], ['a', 'b']):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, '대사'):
                    self.translate(self.response(value))
                self.assertEqual(before, self.project)

    def test_non_object_responses_report_translation_errors(self):
        for response in (None, [], dict(panels=[None]), dict(panels=['bad row'])):
            with self.subTest(response=response), self.assertRaisesRegex(ValueError, '번역'):
                self.translate(response)

    def test_invalid_cast_preserves_existing_translations(self):
        before = copy.deepcopy(self.project)
        for rows in (None, {}, ['bad character'], [{}], [dict(id=[])]):
            with self.subTest(rows=rows):
                with self.assertRaisesRegex(ValueError, '번역'):
                    self.translate(dict(self.response(['다 됐어!']), characters_ko=rows))
                self.assertEqual(before, self.project)

    def test_partial_display_translation_falls_back_per_field_without_changing_english(self):
        before = copy.deepcopy(self.project['panels'])
        response = self.response(['다 됐어!'])
        response['panels'][0].update(description_ko='  씨앗을 심는다.  ', background_ko=['invalid'],
            camera_ko=dict(focus='화분', angle=False, framing='  '), state_ko=None)
        response['panels'][1].update(description_ko={}, camera_ko='bad camera',
            background_ko='햇빛이 드는 정원', state_ko='초록색 셔츠')
        self.translate(response)
        first, second = self.project['panels']
        self.assertEqual('씨앗을 심는다.', first['description_ko'])
        self.assertEqual('ko', first['display_language'])
        self.assertEqual(first['background'], first['background_ko'])
        self.assertEqual(state_summary(first), first['state_ko'])
        self.assertEqual('화분', first['camera_ko']['focus'])
        for key in ('angle', 'framing'):
            self.assertEqual(first['camera'][key], first['camera_ko'][key])
        self.assertEqual(second['description'], second['description_ko'])
        self.assertEqual(('en', 'ko'), (second['display_language'], second['dialogue_language']))
        self.assertEqual(['다 됐어!'], second['dialogues_ko'])
        self.assertEqual('햇빛이 드는 정원', second['background_ko'])
        self.assertEqual('초록색 셔츠', second['state_ko'])
        for key in ('focus', 'framing', 'angle'):
            self.assertEqual(second['camera'][key], second['camera_ko'][key])
        for original, updated in zip(before, self.project['panels']):
            for key in ('description', 'background', 'dialogues', 'camera', 'visual_states'):
                self.assertEqual(original[key], updated[key])

    def test_missing_title_place_and_cast_fields_fall_back_but_user_values_win(self):
        self.project.update(place_ko='', characters_ko=[])
        response = dict(self.response(['다 됐어!']), title=['bad title'], place_ko='   ',
                        characters_ko=[dict(id='actor1', name='알렉스', personality=None, appearance=42)])
        self.translate(response)
        actor = self.project['cast']['actor1']
        self.assertEqual(self.project['title_en'], self.project['title'])
        self.assertEqual(self.project['setting'], self.project['place_ko'])
        self.assertEqual([dict(id='actor1', name='알렉스', personality=actor['personality'],
                               appearance=', '.join(actor['appearance']))], self.project['characters_ko'])
        provided = dict(id='actor1', gender='auto', name='민수', personality='조용함', appearance='갈색 머리')
        self.project.update(place_ko='내 정원', characters_ko=[provided.copy()])
        self.translate(dict(response, place_ko='번역한 정원', title='작은 정원'))
        self.assertEqual('작은 정원', self.project['title'])
        self.assertEqual('내 정원', self.project['place_ko'])
        self.assertEqual([provided], self.project['characters_ko'])

    def test_preserve_plain_and_serialized_lines_and_silence(self):
        for lines in ('다 됐어!', ['다 됐어!'], '["다 됐어!"]'):
            with self.subTest(lines=lines):
                self.translate(self.response(lines))
                self.assertEqual(['다 됐어!'], self.project['panels'][1]['dialogues_ko'])
        self.project['panels'][1]['dialogues'] = []
        self.translate(self.response([]))
        self.assertEqual([], self.project['panels'][1]['dialogues_ko'])


if __name__ == '__main__':
    unittest.main()
