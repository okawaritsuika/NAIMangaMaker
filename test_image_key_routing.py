"""Offline cost preview and worker tests through the actual loopback routes."""
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from engine.iterative_comic import save
from key_store import KeyStore
from server import Server
from test_image_inpaint import fixture


class ImageKeyRoutingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = KeyStore(self.root / 'keys.json',
            probe=lambda token: dict(active=True, v5_remaining_percent=75),
            encrypt=lambda token: token[::-1], decrypt=lambda encrypted: encrypted[::-1])
        self.tokens = ['offline-only-' + name for name in 'ABC']
        self.ids = [self.store.add(token[-1], token)['keys'][-1]['id'] for token in self.tokens]
        self.roles = dict(image=self.ids[0], story=self.ids[1])
        self.store.select(self.roles, dict(mode='balanced', pool=self.ids))

    def setup_server(self):
        _, self.pid, self.gid, self.studio = fixture(self.root / 'stories')
        self.path = f'/api/story/projects/{self.pid}/pages/{self.gid}'
        self.server = Server(('127.0.0.1', 0), self.store, self.root)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        if self.server.story_app:
            self.server.story_app.pool.shutdown()

    def request(self, path, body=None):
        req = urllib.request.Request(f'http://127.0.0.1:{self.server.server_port}' + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={'X-NAIMangaMaker': '1'})
        with urllib.request.urlopen(req, timeout=5) as response:
            return json.load(response)

    def test_quote_binds_same_key_for_normal_and_editor_jobs_without_leaking_token(self):
        self.setup_server()
        quoted, sent = [], []

        def subscription(key):
            quoted.append(key)
            return dict(active=True, tier=3, remaining_percent=75)

        def render(project, page, folder, key, **kwargs):
            sent.append(key)
            return dict(image=folder / 'page.png', settings={})

        with patch('engine.image_cost.subscription', side_effect=subscription), \
                patch('engine.iterative_comic_render.render_page', side_effect=render):
            for index, route in enumerate(('/render', '/studio/render', '/render')):
                quote = self.request(self.path + '/image-cost', {})
                self.assertEqual(quote['image_key_id'], self.ids[index])
                self.assertNotIn('offline-only-', json.dumps(quote))
                body = dict(image_key_id=quote['image_key_id'])
                if route == '/studio/render':
                    body.update({k: v for k, v in self.studio.items() if k != 'inpaint'})
                jid = self.request(self.path + route, body)['job_id']
                job = self.server.stories().get_job(jid)
                limit = time.monotonic() + 5
                while job['status'] in ('queued', 'running') and time.monotonic() < limit:
                    time.sleep(.01)
                self.assertEqual('complete', job['status'], job.get('message'))
                self.assertNotIn('offline-only-', json.dumps(job))
        self.assertEqual(quoted, self.tokens)
        self.assertEqual(sent, quoted)
        self.assertEqual(self.store.image_turns, dict.fromkeys(self.ids, 1))

    def test_cancelled_quotes_do_not_use_turns_and_changed_policy_refuses_old_id(self):
        for _ in range(2):
            self.assertEqual(self.store.credential_for('image', preview=True)[0], self.ids[0])
        self.assertEqual(self.store.image_turns, {})
        self.store.select(self.roles, dict(mode='balanced', pool=self.ids[1:]))
        with self.assertRaises(ValueError):
            self.store.credential_for('image', image_key_id=self.ids[0])
        self.assertEqual(self.store.credential_for('story')[0], self.ids[1])
        self.store.select(self.roles, dict(mode='selected', pool=[]))
        with self.assertRaises(ValueError):
            self.store.credential_for('image', image_key_id=self.ids[1])
        self.assertEqual(self.store.credential_for('image', image_key_id=self.ids[0])[0], self.ids[0])

    def test_retry_can_use_a_fresh_approval_for_a_new_request(self):
        self.setup_server()
        app = self.server.stories()
        with patch('engine.iterative_comic_render.ensure_allowance', side_effect=InterruptedError) as allow:
            job = self.request(self.path + '/render', dict(image_key_id=self.ids[0],
                anlas_confirmed=True, image_settings={'steps': 30}))
            for index in range(2):
                saved = app.get_job(job['job_id'])
                limit = time.monotonic() + 5
                while saved['status'] in ('running', 'queued') and time.monotonic() < limit:
                    time.sleep(.01)
                public = app.public_job(saved)
                self.assertEqual(public['retry_image_settings'], {'steps': 30})
                self.assertFalse(public['saved_image_response'])
                self.assertEqual(allow.call_args.args[0], self.tokens[index])
                self.assertTrue(allow.call_args.kwargs['confirmed'])
                if index == 0:
                    job = self.request('/api/story/jobs/' + saved['id'] + '/retry',
                        dict(restart=False, image_key_id=self.ids[1], anlas_confirmed=True))
        self.assertEqual(allow.call_count, 2)

    def test_changed_key_is_rejected_before_queueing_and_auto_still_selects(self):
        self.setup_server()
        self.store.remove(self.ids[0])
        for path in ('/render', '/studio/render'):
            with self.assertRaises(urllib.error.HTTPError) as raised:
                self.request(self.path + path, dict(image_key_id=self.ids[0]))
            self.assertEqual(raised.exception.code, 400)
            raised.exception.close()
        self.assertEqual(self.server.stories().jobs, {})
        self.assertEqual(self.server.stories().workbench.image_key_provider(), self.tokens[1])

    def test_damaged_project_and_run_files_do_not_lock_workspace(self):
        self.setup_server()
        stories = self.root / 'stories'
        broken = 'p000000000001'
        for sub, name in [('_auto','a000000000002'),('_starts','s000000000002'),(broken,'project')]:
            path = stories / sub / (name + '.json')
            path.parent.mkdir(exist_ok=True)
            path.write_text('{', encoding='utf-8')
        for sub, prefix in [('_starts','s'),('_auto','a')]:
            rid = prefix + '000000000001'
            save(stories/sub/(rid + '.json'), dict(id=rid, created='2026', status='paused',
                project_id=broken, target_panels=1, target_pages=1))
        ws = self.request('/api/workspace')
        self.assertEqual([p['id'] for p in ws['projects']], [self.pid])
        self.assertEqual(ws['auto'] + ws['starts'], [])
        self.assertEqual((stories/broken/'project.json').read_text(encoding='utf-8'), '{')
        save(stories/broken/'project.json', {})
        ws = self.request('/api/workspace')
        self.assertEqual(ws['auto'] + ws['starts'], [])
        app = self.server.stories()
        with patch.object(app.starts, 'launch'):
            pending = app.starts.start(dict(seed='A new story', count=1))['run_id']
        self.assertEqual([s['id'] for s in self.request('/api/workspace')['starts']], [pending])
