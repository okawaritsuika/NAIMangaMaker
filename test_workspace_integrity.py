"""Offline regressions for project isolation, reversible edits and saved prompts."""
import copy
import itertools
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.iterative_comic import save
from engine.iterative_comic_render import build_settings
from test_story_fixture import DemoWorkbench


class WorkspaceIntegrityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.wb = DemoWorkbench(Path(directory.name))
        self.project = self.wb.create(dict(seed='A gardener plants flowers', count=1))
        self.pid = self.project['id']

    def test_unreadable_neighbors_do_not_hide_or_rewrite_valid_projects(self):
        damaged = {}
        for i, value in enumerate(('{', 'null', '[]', '{}'), 1):
            path = self.wb.folder(f'p{i:012x}') / 'project.json'
            path.parent.mkdir()
            path.write_text(value, encoding='utf-8')
            damaged[path] = path.read_bytes()
        for i, updates in enumerate((dict(updated=None), dict(panels=[None]),
                                     dict(id=self.pid)), 5):
            pid = f'p{i:012x}'
            path = self.wb.folder(pid) / 'project.json'
            save(path, {**self.project, 'id': pid, **updates})
            damaged[path] = path.read_bytes()
        self.assertEqual(self.wb.list_projects(),
                         [{k: self.project[k] for k in ('id', 'title', 'updated')}])
        self.assertEqual(self.wb.load(self.pid), self.project)
        self.assertEqual({path: path.read_bytes() for path in damaged}, damaged)

    def test_dialogue_owner_must_be_visible_but_silent_panel_still_allowed(self):
        panel = copy.deepcopy(self.project['panels'][0])
        cast = dict(self.project['cast'], actor2=self.project['cast']['actor1'])
        panel['camera']['subjects'] = ['actor2']
        panel['visual_states'] = {'actor2': panel['visual_states']['actor1']}
        panel['dialogues'] = ['Hello']
        with self.assertRaisesRegex(ValueError, '대사'):
            self.wb.validate(dict(panels=[panel]), cast, 1)
        panel['dialogues'] = []
        self.assertEqual(self.wb.validate(dict(panels=[panel]), cast, 1), [panel])

    def test_restore_follows_links_through_deleted_pages_and_panels(self):
        project = self.project
        cuts = [f'c{i:012x}' for i in range(3)]
        pages = [f'g{i:012x}' for i in range(3)]
        project['panels'] = [dict(project['panels'][0], id=cid) for cid in cuts]
        project['pages'] = [dict(id=gid, panel_ids=[cid]) for gid, cid in zip(pages, cuts)]
        for delete in itertools.permutations(range(3)):
            self.wb.commit(project)
            for i in delete:
                self.wb.delete_page(self.pid, pages[i])
                self.wb.delete_panel(self.pid, cuts[i])
            archived = self.wb.load(self.pid)
            for restore in itertools.permutations(range(3)):
                with self.subTest(delete=delete, restore=restore):
                    self.wb.commit(archived)
                    for i in restore:
                        result = self.wb.restore_page(self.pid, pages[i])
                    self.assertEqual([row['id'] for row in result['pages']], pages)
                    self.assertEqual(result['panels'], project['panels'])
                    self.assertEqual(result['deleted_pages'], [])
                    self.assertEqual(result['deleted_panels'], {})

    def test_restore_keeps_direct_neighbor_precedence_after_new_insertion(self):
        cut = self.project['panels'][0]['id']
        for _ in range(4):
            project = self.wb.page(self.pid, dict(panel_ids=[cut]))
        a, b, c, d = [row['id'] for row in project['pages']]
        self.wb.delete_page(self.pid, b)
        self.wb.delete_page(self.pid, c)
        inserted = self.wb.page(self.pid, dict(panel_ids=[cut], before_page_id=d))['pages'][1]['id']
        result = self.wb.restore_page(self.pid, b)
        self.assertEqual([row['id'] for row in result['pages']], [a, b, inserted, d])

    def saved_prompt(self):
        p = self.wb.page(self.pid, dict(panel_ids=[self.project['panels'][0]['id']]))
        gid = p['pages'][0]['id']
        overrides = dict(prompt='Evening garden', negative_prompt='rain', characters=[])
        self.wb.save_prompt(self.pid, gid, dict(prompt_overrides=overrides))
        preview = self.wb.preview_prompt(self.pid, gid)
        return gid, {key: preview[key] for key in ('width', 'height', 'steps')}

    def test_cost_preview_echo_keeps_saved_prompt_without_persisted_defaults(self):
        gid, echoed = self.saved_prompt()
        self.wb.image_key_provider = lambda: 'offline'

        def render(project, page, folder, key, **kwargs):
            settings, _ = build_settings(project, page)
            self.assertEqual(settings['prompt'], 'Evening garden')
            self.assertEqual(settings['uc'], 'rain')
            self.assertEqual({k: settings[k] for k in echoed}, echoed)
            return dict(image=folder/'page.png', settings=settings)

        with patch('engine.iterative_comic_render.render_page', side_effect=render) as send:
            self.wb.render(self.pid, gid, payload=dict(image_settings=echoed))
            self.wb.render(self.pid, gid, payload=dict(image_settings=echoed, reroll=True))
            self.assertEqual(send.call_count, 2)
        self.assertTrue(self.wb.preview_prompt(self.pid, gid)['overrides_applied'])

    def test_echo_must_not_revalidate_a_stale_saved_prompt(self):
        gid, echoed = self.saved_prompt()
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.wb.render(self.pid, gid, payload=dict(image_settings=dict(echoed, width=1024)))
        project = self.wb.load(self.pid)
        project['panels'][0]['description'] = 'A different scene'
        self.wb.commit(project)
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.wb.render(self.pid, gid, payload=dict(image_settings=echoed))


if __name__ == '__main__':
    unittest.main()
