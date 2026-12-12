"""Offline reference lifecycle checks. No key store, sockets, or live model."""
import base64
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
import zipfile

from PIL import Image, PngImagePlugin

import character_library
from engine import character_references as refs
from engine.iterative_comic import read
from engine_bridge import RemoteApp
from server import Handler, Server
from test_story_fixture import DemoWorkbench


def upload_data(fmt='PNG', *, size=(24, 12), **options):
    image = Image.new('RGBA' if fmt == 'PNG' else 'RGB', size, 'green')
    raw = io.BytesIO()
    image.save(raw, format=fmt, **options)
    return 'data:image/' + fmt.lower() + ';base64,' + base64.b64encode(raw.getvalue()).decode()


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.wb = DemoWorkbench(self.root / 'stories')
        self.image_id = refs.store_image(self.wb.directory, upload_data())
        self.ref = dict(id=self.image_id, type='character', enabled=True)

    def test_png_normalized_by_pixels_without_text_or_alpha_metadata(self):
        info = PngImagePlugin.PngInfo()
        info.add_text('Comment', 'private prompt')
        duplicate = refs.store_image(self.wb.directory, upload_data(pnginfo=info))
        self.assertEqual(duplicate, self.image_id)
        raw = refs.load_image(self.wb.directory, self.image_id)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), self.image_id)
        self.assertNotIn(b'private prompt', raw)
        with Image.open(io.BytesIO(raw)) as image:
            self.assertEqual(('PNG', 'RGB', (24, 12)), (image.format, image.mode, image.size))
            self.assertFalse(image.info)
        files = list((self.wb.directory / '_character_references').iterdir())
        self.assertEqual([self.image_id + '.png'], [p.name for p in files])
        files[0].write_bytes(b'tampered')
        with self.assertRaises(ValueError):
            refs.load_image(self.wb.directory, self.image_id)
        refs.store_image(self.wb.directory, upload_data())
        self.assertEqual(raw, refs.load_image(self.wb.directory, self.image_id))

    def test_formats_size_limits_and_paths(self):
        for fmt in ('PNG', 'JPEG', 'WEBP'):
            image_id = refs.store_image(self.wb.directory, upload_data(fmt, size=(3072, 384)))
            with Image.open(io.BytesIO(refs.load_image(self.wb.directory, image_id))) as image:
                self.assertEqual(('PNG', (2048, 256)), (image.format, image.size))
        exif = Image.Exif()
        exif[274] = 6  # Rotate 90 degrees clockwise.
        exif[270] = 'private description'
        rotated = refs.store_image(self.wb.directory, upload_data('JPEG', exif=exif))
        png = refs.load_image(self.wb.directory, rotated)
        self.assertNotIn(b'private description', png)
        with Image.open(io.BytesIO(png)) as image:
            self.assertEqual((12, 24), image.size)
            self.assertFalse(image.getexif())
        animated = upload_data(save_all=True, append_images=[Image.new('RGBA', (24, 12), 'red')])
        for invalid in (animated, upload_data(size=(8193, 1)), upload_data().replace('image/png', 'image/jpeg'),
                        'data:image/png;base64,Zm9v', 'data:image/png;base64,?!', 'data:image/svg+xml;base64,',
                        'file:///C:/image.png', None, {}, 'x' * (refs.MAX_UPLOAD_BYTES + 1)):
            with self.assertRaises(ValueError):
                refs.store_image(self.wb.directory, invalid)
        for invalid in ('../image.png', 'a' * 63, 'Z' * 64, 'b' * 64, self.image_id + '.png', None):
            with self.assertRaises(ValueError):
                refs.load_image(self.wb.directory, invalid)

    def test_descriptor_rejects_implicit_consent_or_embedded_images(self):
        valid = [dict(self.ref, type=t, enabled=t != 'style') for t in refs.TYPES]
        self.assertEqual(valid, refs.validate_references(valid))
        for bad in (None, {}, [None], [self.ref, self.ref], [dict(self.ref, image=upload_data())],
                    [dict(self.ref, enabled=1)], [dict(id=self.image_id, type='style')],
                    [dict(self.ref, id='../../evil')], [dict(self.ref, type='other')],
                    [dict(self.ref, id=f'{i:064x}') for i in range(refs.MAX_REFERENCES + 1)]):
            with self.assertRaises(ValueError):
                refs.validate_references(bad)

    def test_optional_strength_validates_and_survives_preset_and_story_edits(self):
        for strength in (0, 1, 0.41, 5):
            rows = [dict(self.ref, strength=strength)]
            self.assertEqual(rows, refs.validate_references(rows))
        for invalid in (-.01, 5.01, None, True, '1', float('inf'), float('nan'), {}, []):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                refs.validate_references([dict(self.ref, strength=invalid)])
        old = character_library.store(self.wb, dict(name='Alex', references=[self.ref]))['character']
        self.assertNotIn('strength', old['references'][0])
        rows = [dict(self.ref, type='style', strength=0.36)]
        character_library.store(self.wb, dict(id=old['id'], references=rows))
        preset = character_library.public(self.wb)['characters'][0]
        self.assertEqual(preset['references'], rows)
        project = self.wb.create(dict(seed='A garden', characters=[dict(preset, id='actor1')]))
        wb = DemoWorkbench(self.wb.directory)
        actor = wb.load(project['id'])['characters_ko'][0]
        self.assertEqual(actor['references'], rows)
        changed = [dict(self.ref, type='outfit', strength=0)]
        wb.settings(project['id'], dict(direction=project['direction_ko'], place=project['place_ko'],
                                        characters=[dict(actor, references=changed)]))
        self.assertEqual(wb.load(project['id'])['characters_ko'][0]['references'], changed)
        self.assertEqual(character_library.public(wb)['characters'][0]['references'], rows)
        self.assertEqual(wb.demo_calls, [])

    def test_preset_history_legacy_edits_and_project_independence(self):
        actor = character_library.store(self.wb, dict(name='Alex'))['character']
        self.assertNotIn('references', actor)
        preset_id = actor['id']
        updated = character_library.store(self.wb, dict(id=preset_id, references=[self.ref]))['character']
        project = self.wb.create(dict(seed='A garden', characters=[dict(updated, id='actor1')]))
        renamed = character_library.store(self.wb, dict(id=preset_id, name='Avery'))['character']
        self.assertEqual([self.ref], renamed['references'])
        cleared = character_library.store(self.wb, dict(id=preset_id, references=[]))['character']
        self.assertEqual([], cleared['references'])
        self.assertEqual(cleared, character_library.public(self.wb)['characters'][0])
        self.assertEqual(4, cleared['revision'])
        history = read(character_library.path(self.wb))['characters'][0]['history']
        self.assertEqual([self.ref], history[1]['snapshot']['references'])
        character_library.archive(self.wb, preset_id)
        self.assertEqual([], character_library.public(self.wb)['characters'])
        self.assertEqual([self.ref], self.wb.load(project['id'])['characters_ko'][0]['references'])

    def test_reference_only_actor_survives_new_project_reload_and_unlink(self):
        for mode in ('full', 'dialogue', 'off'):
            with self.subTest(mode=mode):
                project = self.wb.create(dict(seed='정원 가꾸기', characters=[dict(id='actor1', references=[self.ref])],
                                              generation_options=dict(translation_mode=mode)))
                pid = project['id']
                wb = DemoWorkbench(self.wb.directory)
                loaded = wb.public(wb.load(pid))
                self.assertEqual([self.ref], loaded['characters_ko'][0]['references'])
                self.assertNotIn(self.image_id, wb.facts(project))
                self.assertNotIn(self.image_id, json.dumps(self.wb.demo_calls))
                options = dict(direction=loaded['direction_ko'], place=loaded['place_ko'])
                preserved = wb.settings(pid, dict(**options, characters=[dict(id='actor1')]))
                self.assertEqual([self.ref], preserved['characters_ko'][0]['references'])
                cleared = wb.settings(pid, dict(**options, characters=[dict(id='actor1', references=[])]))
                self.assertEqual([], wb.load(pid)['characters_ko'][0]['references'])
                self.assertEqual(project['cast'], cleared['cast'])
                self.assertEqual(project['panels'], cleared['panels'])
                self.assertEqual([], wb.demo_calls)

    def test_reordering_and_text_edits_keep_links_by_id_and_out_of_story(self):
        actors = [dict(id='actor1', name='Alex', references=[self.ref]),
                  dict(id='actor7', name='Jo', references=[dict(self.ref, type='style', enabled=False)])]
        project = self.wb.create(dict(seed='A garden', characters=actors))
        pid = project['id']
        options = dict(direction=project['direction_ko'], place=project['place_ko'])
        updated = self.wb.settings(pid, dict(**options, characters=[
            dict(id='actor7', name='조'), dict(id='actor1', name='Alex')]))
        self.assertEqual([actors[1]['references'], actors[0]['references']],
                         [a['references'] for a in updated['characters_ko']])
        self.assertNotIn(self.image_id, json.dumps(self.wb.demo_calls))
        self.assertNotIn(self.image_id, self.wb.facts(updated))
        for path in self.wb.folder(pid).glob('operations/*/input_en.json'):
            self.assertNotIn('references', path.read_text(encoding='utf-8'))
        with zipfile.ZipFile(self.wb.export(pid)) as archive:
            self.assertEqual({'project.json', 'index.html'}, set(archive.namelist()))
            self.assertNotIn(b'data:image', archive.read('project.json'))
        with self.assertRaises(ValueError):
            self.wb.settings(pid, dict(**options, characters=[actors[0]]))

    def test_interrupted_translation_recovers_references_without_resending_story(self):
        class Interrupted(DemoWorkbench):
            def reply(self, folder, name, task):
                if name == 'output_translation':
                    raise ValueError('fixture interruption')
                return super().reply(folder, name, task)

        app = RemoteApp(Interrupted(self.wb.directory))
        jid = app.job('create', dict(seed='A garden', characters=[dict(id='actor1', references=[self.ref])]))['job_id']
        app.pool.shutdown()
        failed = app.get_job(jid)
        self.assertEqual(('failed', 'output_translation'), (failed['status'], failed['stage']))
        restarted = RemoteApp(DemoWorkbench(self.wb.directory))
        child = restarted.retry(jid)['job_id']
        restarted.pool.shutdown()
        self.assertEqual('complete', restarted.get_job(child)['status'])
        self.assertEqual(['output_translation'], [c['stage'] for c in restarted.workbench.demo_calls])
        self.assertNotIn(self.image_id, json.dumps(restarted.workbench.demo_calls))
        self.assertEqual([self.ref], self.wb.load(failed['project_id'])['characters_ko'][0]['references'])

    def test_upload_get_draft_and_removal_using_actual_handlers(self):
        app = RemoteApp(self.wb)
        self.addCleanup(app.pool.shutdown)
        server = SimpleNamespace(server_port=9000, data_dir=self.root, stories=lambda: app,
                                 story_lock=threading.RLock(), reference_upload_lock=threading.Lock())
        server.workspace = lambda: Server.workspace(server)

        def request(path, data=None, *, length=None, auth='1'):
            handler = Handler.__new__(Handler)
            handler.path, handler.server = path, server
            responses = []
            handler.reply = lambda status, value, mime=None: responses.append((status, value, mime))
            raw = json.dumps(data).encode()
            handler.headers = {'Host':'127.0.0.1:9000', 'Content-Length':str(length or len(raw)), 'X-NAIMangaMaker':auth}
            handler.rfile = io.BytesIO(raw)
            handler.command = 'GET' if data is None else 'POST'
            if data is None:
                handler.do_GET()
            else:
                handler.do_POST()
            self.assertEqual(1, len(responses))
            return responses[0]

        upload = '/api/character-references'
        self.assertEqual(403, request(upload, dict(image=upload_data()), auth='')[0])
        self.assertEqual(400, request(upload, {}, length=refs.MAX_UPLOAD_BYTES + 1)[0])
        self.assertEqual(400, request(upload, dict(image='not a data URI'))[0])
        self.assertEqual((200, {'id': self.image_id}), request(upload, dict(image=upload_data()))[:2])
        self.assertEqual((200, refs.load_image(self.wb.directory, self.image_id), 'image/png'),
                         request(upload + '/' + self.image_id))
        self.assertEqual(404, request(upload + '/' + '0' * 64)[0])
        self.assertEqual(404, request('/files/_character_references/' + self.image_id + '.png')[0])
        post = '/api/workspace/draft'
        draft = dict(storySeed='Alex', characters=[dict(id='actor2', references=[self.ref])])
        self.assertEqual(200, request(post, draft)[0])
        bad = copy.deepcopy(draft)
        bad['characters'][0]['references'][0]['id'] = upload_data()
        self.assertEqual(400, request(post, bad)[0])
        self.assertEqual(draft, request('/api/workspace')[1]['draft'])
        draft['characters'] = []
        self.assertEqual(200, request(post, draft)[0])
        self.assertEqual(draft, request('/api/workspace')[1]['draft'])
        # This fake server has no credential store. A purely local edit must still work.
        project = self.wb.create(dict(seed='A garden'))
        rows = project['characters_ko']
        rows[0]['references'] = [self.ref]
        status, body, _ = request('/api/story/projects/' + project['id'] + '/settings',
                                  dict(characters=rows, direction=project['direction_ko'], place=project['place_ko']))
        self.assertEqual(200, status)
        app.pool.shutdown()
        self.assertEqual('complete', app.get_job(body['job_id'])['status'])
        self.assertEqual([self.ref], self.wb.load(project['id'])['characters_ko'][0]['references'])


if __name__ == '__main__':
    unittest.main()
