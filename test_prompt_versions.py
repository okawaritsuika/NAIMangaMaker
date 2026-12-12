"""Offline checks for per-comic prompt selection and request recovery."""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from engine import iterative_comic_render as render
from engine.iterative_comic import Workbench, read, save
from engine.iterative_director import PROMPT, V1_PROMPT
from engine.prompt_management import COMIC_GUIDANCE, prepare_request
from engine.translation_modes import options
from engine_bridge import RemoteApp
from test_story_fixture import DemoWorkbench


class ProfileWorkbench(DemoWorkbench):
    # Exercise production prompt preparation. Replace just the network stage.
    call = Workbench.call


class PromptVersions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.wb = ProfileWorkbench(Path(temp.name))
        self.calls = []

        def offline(wb, folder, stage, request):
            task = request['messages'][-1]['content']
            self.calls.append((stage, task))
            result = wb.reply(folder, stage, task)
            if stage == 'cast_plan':
                result['story_idea'] = 'A small plant grows through a crack in the table.'
            return result

        self.enterContext(patch('engine.iterative_recovery.run_stage', side_effect=offline))
        self.app = RemoteApp(self.wb)
        self.addCleanup(self.app.pool.shutdown)

    def run_book(self, version, auto):
        self.calls.clear()
        settings = dict(prompt_version=version,translation_mode='full',concise_prompts=True)
        brief = dict(seed='첫 정원',count=3,generation_options=settings)
        runner = self.app.auto if auto else self.app.starts
        args = (dict(brief=brief,target_pages=2,panels_per_page=2,render_images=False,
                     generation_options=settings) if auto else brief)
        rid = runner.start(args)['run_id']
        runner.threads[rid].join(10)
        run = runner.get(rid)
        self.assertEqual(run['status'], 'complete', run['message'])
        project = self.wb.load(run['project_id'])
        self.assertEqual(self.wb.public(project)['generation_options']['prompt_version'], version)
        self.assertEqual(run['generation_options']['prompt_version'], version)
        stages = {name for name, _ in self.calls}
        self.assertTrue({'story','input_translation','output_translation'} <= stages)
        for name, task in self.calls:
            if name in COMIC_GUIDANCE:
                self.assertEqual(task.startswith(COMIC_GUIDANCE[name]),version == 'v2',name)
            self.assertNotIn('prompt_version',task)
        self.assertGreaterEqual(sum(stage == 'story' for stage, _ in self.calls),2)
        if auto:
            director = next(task for stage,task in self.calls if stage == 'director')
            cast = next(task for stage,task in self.calls if stage == 'cast_plan')
            self.assertIn(V1_PROMPT if version == 'v1' else PROMPT, director)
            self.assertEqual('target_slots_left' in director,version == 'v2')
            self.assertEqual('story_idea' in cast,version == 'v2')
            self.assertEqual('story_idea' in project,version == 'v2')
            page = project['pages'][0]
            settings, audit = render.build_settings(project,page)
            self.assertEqual(audit['render_version'],render.STYLE_FIRST_RENDER_VERSION if version == 'v1'
                             else render.RENDER_VERSION)
            preview = self.wb.preview_prompt(project['id'],page['id'])
            self.assertEqual(preview['render_version'], audit['render_version'])
            self.assertEqual(preview['prompt'], settings['prompt'])
            self.assertEqual(' Text: ' in preview['prompt'],version == 'v2')
        return project

    def test_auto_books_in_same_workbench_keep_their_own_versions(self):
        old = self.run_book('v1',True)
        self.run_book('v2',True)
        self.assertEqual(self.wb.load(old['id'])['generation_options']['prompt_version'],'v1')

    def test_manual_story_extension_settings_and_validation(self):
        for version in ('v1','v2'):
            p = self.run_book(version,False)
            details = dict(place=p['place_ko'],direction=p['direction_ko'],characters=p['characters_ko'])
            updated = self.wb.settings(p['id'],dict(details,generation_options=dict(translation_mode='off')))
            self.assertEqual(updated['generation_options']['prompt_version'],version)
            other = 'v2' if version == 'v1' else 'v1'
            with self.assertRaises(ValueError):
                self.wb.settings(p['id'],dict(details,generation_options=dict(prompt_version=other)))
        for invalid in ('V1','v3',None,False,{}):
            with self.assertRaises(ValueError):
                options(dict(prompt_version=invalid))

    def test_profile_overrides_and_saved_requests_keep_priority(self):
        base = dict(model='xialong-v1',messages=[dict(role='system',content='System'),
                                                dict(role='user',content='Task')])
        folder = self.wb.directory/'saved'
        first = prepare_request(self.wb,folder,'story',base,generation_options=dict(prompt_version='v1'))
        self.assertEqual(first,base)
        save(folder/'story_request.json',first)
        self.assertEqual(read(folder/'story_prompt_profile.json')['prompt_version'],'v1')
        config = dict(before_task='Personal instruction')
        with patch('engine.prompt_management._profiles',return_value=dict(
                profiles={'story':config},bindings={},presets={},revision=1)):
            self.assertEqual(prepare_request(self.wb,folder,'story',copy.deepcopy(base)),first)
            for version in ('v1','v2'):
                result = prepare_request(self.wb,self.wb.directory/version,'story',base,
                                         generation_options=dict(prompt_version=version))
                self.assertEqual(result['messages'][-1]['content'],'Personal instruction\n\nTask')
        implicit = prepare_request(self.wb,self.wb.directory/'legacy','story',base)
        self.assertTrue(implicit['messages'][-1]['content'].startswith(COMIC_GUIDANCE['story']))
        self.assertNotIn('prompt_version',options())
