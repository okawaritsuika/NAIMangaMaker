"""Offline checks for optional story proposals and saved automatic comic requests."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from engine.context_budget import fit_request
from engine.iterative_comic import Workbench, read, save
from engine.iterative_comic_render import build_settings, payload
from engine.iterative_comic_server import App
from engine.iterative_director import build_context, plan_next, validate_decision
from test_story_fixture import DemoWorkbench, final_json


BUDGET = dict(target_pages=2, panels_per_page=[3, 4])
IDEA = 'A brass compass hidden in an empty pot points to a missing garden key.'


class ProposalWorkbench(DemoWorkbench):
    proposal = dict(story_idea='  ' + IDEA + '  ')

    def reply(self, folder, name, task):
        response = super().reply(folder, name, task)
        if name == 'cast_plan':
            response.update(self.proposal)
        return response


class AutoIdeaTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.wb = ProposalWorkbench(self.root)
        network = self.enterContext(patch('urllib.request.urlopen', side_effect=AssertionError('Offline tests only')))
        self.addCleanup(network.assert_not_called)

    def test_last_slot_uses_one_beat_without_rewriting_two_beat_proposal(self):
        context = dict(current_page_slots=1, closing_required=False, emphasis_allowed=True)
        proposal = dict(action='expand', count=2, intent='story', dialogue='auto',
                        reason_en='Reveal the flower.', instruction='Show the flower and a reaction.')
        original = copy.deepcopy(proposal)
        decision = validate_decision(proposal, context)
        self.assertEqual(1, decision['count'])
        self.assertIn('ONE slot', decision['instruction'])
        self.assertEqual(proposal, original)
        self.assertEqual(2, validate_decision(proposal, dict(context, current_page_slots=2))['count'])
        with self.assertRaises(ValueError):
            validate_decision(dict(proposal, count=3), context)

    def test_automatic_pair_can_include_a_silent_reaction(self):
        class MixedShots(ProposalWorkbench):
            def reply(self, folder, name, task):
                reply = super().reply(folder, name, task)
                if name == 'story' and (folder / 'before.json').exists():
                    reply['panels'][0]['dialogues'] = []
                return reply

        app = App(MixedShots(self.root))
        self.addCleanup(app.pool.shutdown)
        rid = app.auto.start(dict(brief=dict(seed='A garden'), target_pages=1,
                                  panels_per_page=4, render_images=False))['run_id']
        app.auto.threads[rid].join(10)
        run = app.auto.get(rid)
        self.assertEqual('complete', run['status'], run['message'])
        self.assertEqual('with', run['decisions'][0]['dialogue'])
        panels = app.workbench.load(run['project_id'])['panels']
        self.assertEqual([0, 1], [len(p['dialogues_ko']) for p in panels[2:]])
        self.assertEqual(1, sum(j['kind'] == 'expand' for j in app.jobs.values()))

    def test_optional_extra_page_does_not_reset_target_length(self):
        project = self.wb.create(dict(seed='A garden', count=1))
        for page, remaining in [(1, 4), (2, 1), (3, 0)]:
            context = build_context(project, dict(target_pages=2, panels_per_page=3,
                                    current_page_slots=1, page_number=page, completed_pages=page-1))
            self.assertEqual(remaining, context['target_slots_left'])
            self.assertEqual(1, context['current_page_slots'])

    def test_rate_limit_waits_for_resume_and_reuses_finished_story(self):
        class Limited(ProposalWorkbench):
            blocked = True

            def reply(self, folder, name, task):
                if name == 'output_translation' and self.blocked:
                    save(folder / name / 'result.json', dict(http_status=429, error_type='HTTPError'))
                    raise HTTPError('https://example.invalid/', 429, 'Too Many Requests', {}, None)
                return super().reply(folder, name, task)

        app = App(Limited(self.root))
        self.addCleanup(app.pool.shutdown)
        rid = app.auto.start(dict(brief=dict(seed='A garden'), target_pages=1,
                                  panels_per_page=3, render_images=False))['run_id']
        app.auto.threads[rid].join(10)
        failed = app.auto.get(rid)
        self.assertEqual('failed', failed['status'])
        self.assertIn('이어서 진행', failed['message'])
        self.assertEqual(1, len(app.jobs))
        calls = app.workbench.demo_calls
        before = len(calls)
        app.workbench.blocked = False
        app.auto.resume(rid)
        app.auto.threads[rid].join(10)
        result = app.auto.get(rid)
        self.assertEqual('complete', result['status'], result['message'])
        self.assertEqual('output_translation', calls[before]['stage'])

    def test_one_line_start_keeps_budget_and_proposal_out_of_accepted_events_and_image(self):
        brief = dict(seed='화분', dialogue='none')
        app = App(self.wb)
        try:
            with patch.object(app.auto, 'launch'):
                rid = app.auto.start(dict(brief=brief, target_pages=2, min_panels_per_page=3,
                                          max_panels_per_page=4, render_images=False))['run_id']
            self.assertEqual(BUDGET, app.auto.get(rid)['brief']['_comic_budget'])
            self.assertEqual(dict(seed='화분', dialogue='none'), brief)
        finally:
            app.pool.shutdown()

        resumed = App(ProposalWorkbench(self.root))
        self.addCleanup(resumed.pool.shutdown)
        resumed.auto.resume(rid)
        resumed.auto.threads[rid].join(10)
        run = resumed.auto.get(rid)
        self.assertEqual('complete', run['status'], run['message'])
        wb = resumed.workbench
        project = wb.load(run['project_id'])
        calls = wb.demo_calls
        plans = [final_json(c['task']) for c in calls if c['stage'] == 'cast_plan']
        self.assertEqual(1, len(plans))
        self.assertEqual(BUDGET, plans[0]['comic_budget'])
        self.assertEqual('화분', project['seed_ko'])
        self.assertEqual(plans[0]['seed'], project['seed_en'])
        self.assertEqual(IDEA, project['story_idea'])
        opening = next(c['task'] for c in calls if c['stage'] == 'story')
        self.assertIn(IDEA, opening)
        self.assertIn(json.dumps(BUDGET), opening)
        decisions = [final_json(c['task']) for c in calls if c['stage'] == 'director']
        self.assertTrue(decisions)
        for context in decisions:
            self.assertEqual(IDEA, context['story_idea'])
            self.assertEqual('none', context['user_dialogue'])
            self.assertEqual(project['seed_en'], context['initial_brief'])
            self.assertNotIn(IDEA, json.dumps(context['accepted_story']))
        self.assertNotIn(IDEA, wb.facts(project))
        self.assertNotIn(IDEA, json.dumps(project['panels']))
        page = project['pages'][0]
        without = copy.deepcopy(project)
        without.pop('story_idea')
        settings, audit = build_settings(project, page)
        baseline, old_audit = build_settings(without, page)
        self.assertEqual(payload(baseline), payload(settings))
        self.assertEqual(old_audit['prompt_source_sha256'], audit['prompt_source_sha256'])
        self.assertNotIn(IDEA, json.dumps(payload(settings)))

    def test_explicit_cast_skips_planner_and_long_brief_survives_context_fitting(self):
        seed = 'Plant a garden. ' + 'a' * (200000 - len('Plant a garden. End here.')) + 'End here.'
        cast = [dict(id='actor1', name='Alex', gender='boy', appearance='green shirt', personality='Patient'),
                dict(id='actor7', name='Rin', gender='girl', appearance='blue hat', personality='Cheerful')]
        project = self.wb.create(dict(seed=seed, characters=copy.deepcopy(cast), count=2,
                                      _auto_prepare_cast=True, _comic_budget=BUDGET))
        self.assertFalse(any(c['stage'] == 'cast_plan' for c in self.wb.demo_calls))
        self.assertNotIn('story_idea', project)
        self.assertEqual(cast, project['characters_ko'])
        self.assertEqual('Rin', project['cast']['actor7']['name'])
        self.assertEqual('girl', project['cast']['actor7']['gender'])
        task = next(c['task'] for c in self.wb.demo_calls if c['stage'] == 'story')
        operation = self.wb.folder(project['id']) / 'operations' / project['operations'][0]['id']
        with patch('engine.context_budget._summarize', return_value='Plant a garden. End here.') as summarize:
            fitted = fit_request(self.wb, operation, 'story', dict(messages=[dict(role='user', content=task)]))
        summarize.assert_called_once()
        self.assertEqual(seed, summarize.call_args.args[2])
        compact = fitted['messages'][0]['content']
        self.assertIn('blue hat', compact)
        self.assertIn('comic_budget', compact)
        self.assertNotIn(seed, compact)
        self.assertEqual(seed, self.wb.load(project['id'])['seed_ko'])
        self.assertEqual(seed, read(operation / 'input_ko.json')['seed'])
        self.assertEqual(seed, read(operation / 'input_en.json')['seed'])

    def test_omitted_or_invalid_proposal_keeps_the_cast_and_original_brief(self):
        for optional in ({}, {'story_idea': None}, {'story_idea': 1}, {'story_idea': [IDEA]},
                         {'story_idea': '  '}, {'story_idea': 'x' * 801}):
            with self.subTest(proposal=optional):
                self.wb.proposal = optional
                project = self.wb.create(dict(seed='Plant a garden', _auto_prepare_cast=True, _comic_budget=BUDGET))
                self.assertEqual('Alex', project['cast']['actor1']['name'])
                self.assertNotIn('story_idea', project)
                context = build_context(project, dict(target_pages=2, panels_per_page=3))
                self.assertNotIn('story_idea', context)
                self.assertEqual('Plant a garden', context['initial_brief'])
                folder = self.wb.folder(project['id']) / 'operations' / project['operations'][0]['id']
                self.assertNotIn('story_idea', read(folder / 'input_en.json'))

    def test_legacy_auto_and_manual_creation_skip_idea_instructions(self):
        for flags in (dict(_auto_prepare_cast=True), dict(_comic_budget=BUDGET)):
            with self.subTest(flags=flags):
                self.wb.demo_calls.clear()
                project = self.wb.create(dict(seed='Plant a garden', **flags))
                stages = [c['stage'] for c in self.wb.demo_calls]
                self.assertEqual('_auto_prepare_cast' in flags, 'cast_plan' in stages)
                self.assertNotIn('story_idea', project)
                for call in self.wb.demo_calls:
                    self.assertNotIn('comic_budget', call['task'])
                    self.assertNotIn('story_idea', call['task'])
                    self.assertNotIn(IDEA, call['task'])

    def test_director_resumes_saved_context_with_legacy_request_or_only_a_prompt_snapshot(self):
        wb = Workbench(self.root, key_provider=DemoWorkbench.no_key)
        context = dict(current_page_slots=1, closing_required=False, emphasis_allowed=False)
        task = 'Saved editor instructions.\nContext:\n' + json.dumps(context)
        decision = dict(action='stop', instruction='', reason_en='The flowers are planted.')
        profile = self.root / 'profile'
        legacy = self.root / 'legacy'
        with patch('engine.iterative_recovery.run_stage', return_value=decision) as stage:
            wb.call(profile, 'director', task, model='glm-4-6')
            snapshot = read(profile / 'director_prompt_profile.json')
            save(legacy / 'director_request.json', snapshot['base_request'])
            for folder, expected in ((profile, snapshot['request']), (legacy, snapshot['base_request'])):
                with self.subTest(folder=folder.name):
                    save(folder / 'director_context.json', context)
                    with patch('engine.iterative_director.build_context', side_effect=AssertionError('Must resume')):
                        result = plan_next(wb, dict(story_idea=IDEA), {}, folder)
                    self.assertTrue(result['should_end'])
                    self.assertEqual(expected, stage.call_args.args[-1])
                    self.assertEqual(context, read(folder / 'director_context.json'))


if __name__ == '__main__':
    unittest.main()
