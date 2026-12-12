"""Exercise the real job, retry and automatic-run paths with offline transports."""
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from engine import image_inpaint
from engine.iterative_comic import read, save
from engine.iterative_comic_server import App
from test_image_inpaint import fixture
from test_render_metadata import png_bytes, response_zip
from test_story_fixture import DemoWorkbench


class ImageRecoverySafety(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.network = self.enterContext(patch('urllib.request.urlopen', side_effect=TimeoutError))
        self.allowance = self.enterContext(patch('engine.iterative_comic_render.ensure_allowance', return_value={}))

    def create_app(self, wb):
        wb.image_key_provider = lambda: 'offline-key'
        app = App(wb)
        self.addCleanup(app.pool.shutdown)
        return app

    def page(self):
        wb = DemoWorkbench(self.root)
        project = wb.create(dict(seed='A small garden', count=1))
        pid = project['id']
        project = wb.page(pid, dict(panel_ids=[project['panels'][0]['id']]))
        return self.create_app(wb), pid, project['pages'][0]['id']

    def wait_job(self, app, result):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            with app.lock:
                job = app.get_job(result['job_id'])
                if job['status'] in ('complete', 'failed') and job['project_id'] not in app.active:
                    return job
            time.sleep(.01)
        self.fail('Job did not settle')

    @staticmethod
    def response(request, **kwargs):
        body = json.loads(request.data)
        actual = dict(body['parameters'], prompt=body['input'])
        actual['uc'] = actual.pop('negative_prompt')
        return io.BytesIO(response_zip(png_bytes(body['parameters'], actual)))

    def test_timeout_waits_for_explicit_resume_and_respects_manual_page(self):
        app, pid, gid = self.page()
        rid = app.auto.start(dict(project_id=pid, target_pages=3, panels_per_page=1,
                                  render_images=True))['run_id']
        app.auto.threads[rid].join(5)
        run = app.auto.get(rid)
        self.assertEqual(run['status'], 'failed')
        self.assertEqual(self.network.call_count, 1)
        with self.assertRaises(ValueError):
            app.retry(run['current_job_id'], automatic=True)
        app.auto.resume(rid)
        app.auto.threads[rid].join(5)
        self.assertEqual(run['status'], 'failed')
        self.assertEqual(self.network.call_count, 2)
        self.network.side_effect = self.response
        job = self.wait_job(app, app.job('render', {}, pid, gid))
        self.assertEqual(job['status'], 'complete', job.get('error'))
        # The last image can also be the final pending step after an end decision.
        run['stop'] = True
        app.auto.resume(rid)
        app.auto.threads[rid].join(5)
        self.assertEqual(run['status'], 'complete', run['message'])
        self.assertEqual(self.network.call_count, 3)

    def test_new_image_request_cannot_inherit_prior_cost_approval(self):
        app, pid, gid = self.page()
        approval = dict(anlas_confirmed=True, image_key_id='offline-key-id')
        job = self.wait_job(app, app.job('render', approval, pid, gid))
        original = job
        self.assertEqual(job['status'], 'failed')
        self.assertTrue(self.allowance.call_args.kwargs['confirmed'])
        for restart in (False, True):
            job = self.wait_job(app, app.retry(job['id'], restart=restart))
            self.assertFalse(self.allowance.call_args.kwargs['confirmed'])
            self.assertNotIn('anlas_confirmed', job['payload'])
            self.assertNotIn('image_key_id', job['payload'])
            self.assertEqual(original['payload'], approval)

    def test_image_zip_before_png_is_recovered_locally(self):
        app, pid, gid = self.page()
        self.network.side_effect = self.response
        with patch('zipfile.ZipFile.read', side_effect=OSError('interrupted extraction')):
            job = self.wait_job(app, app.job('render', {}, pid, gid))
        folder = app.workbench.folder(pid) / job['stage_folder']
        self.assertTrue((folder / 'response.zip').exists())
        self.assertFalse((folder / 'page.png').exists())
        app = self.create_app(DemoWorkbench(self.root))
        with patch.object(app.workbench, 'image_key_provider', side_effect=AssertionError('no new credentials')):
            retried = self.wait_job(app, app.retry(job['id']))
        self.assertEqual(retried['status'], 'complete', retried.get('error'))
        self.assertEqual(self.network.call_count, 1)
        self.assertTrue((folder / 'page.png').exists())

    def test_inpaint_retry_composites_saved_zip_and_grays_only_masked_pixels(self):
        wb, pid, gid, data = fixture(self.root)
        app = self.create_app(wb)
        data['image_settings']['color_mode'] = 'monochrome'
        data['anlas_confirmed'] = True
        archive = response_zip(image_inpaint.png(Image.new('RGB', (256, 256), 'red')))
        self.network.side_effect = lambda *args, **kwargs: io.BytesIO(archive)
        with patch('engine.image_cost.ensure_allowance', return_value={}), \
                patch.object(image_inpaint, 'blend_mask', side_effect=OSError('interrupted composite')):
            job = self.wait_job(app, app.job('studio_render', data, pid, gid))
        folder = app.workbench.folder(pid) / job['stage_folder']
        self.assertTrue((folder / 'response.zip').exists())
        self.assertFalse((folder / 'page.png').exists())
        with patch.object(app.workbench, 'image_key_provider', side_effect=AssertionError('no new credentials')):
            retried = self.wait_job(app, app.retry(job['id']))
        self.assertEqual(retried['status'], 'complete', retried.get('error'))
        self.assertEqual(self.network.call_count, 1)
        self.assertTrue(read(folder / 'attempt.json')['unmasked_pixels_preserved'])
        with Image.open(folder / 'page.png') as image:
            self.assertEqual(image.getpixel((0, 0)), (20, 50, 80, 255))
            r, g, b, _ = image.getpixel((100, 100))
            self.assertEqual(r, g)
            self.assertEqual(g, b)

    def test_broken_auto_records_and_projects_do_not_hide_other_runs(self):
        record = dict(id='a000000000001', project_id='p000000000001', status='paused',
                      target_pages=2, created='2026-01-01')
        auto = self.root / '_auto'
        save(auto / 'a000000000001.json', record)
        save(auto / 'a000000000002.json', dict(record, id='a000000000002', project_id='p000000000002'))
        save(auto / 'a000000000003.json', [])
        (auto / 'a000000000004.json').write_text('{', encoding='utf-8')
        damaged = self.root / 'p000000000002' / 'project.json'
        damaged.parent.mkdir()
        damaged.write_text('{', encoding='utf-8')
        jobs = self.root / '_jobs'
        save(jobs / 'j000000000001.json', dict(id='j000000000001', kind='render', status='complete'))
        save(jobs / 'j000000000002.json', dict(id='j000000000002', kind='render', status='failed',
            project_id='p000000000002', operation_id='o000000000001', base_sha256='', payload={}))
        save(jobs / 'j000000000003.json', [])
        app = self.create_app(DemoWorkbench(self.root))
        self.assertEqual([r['id'] for r in app.auto.list()], [record['id']])
        self.assertEqual([j['id'] for j in app.list_jobs()], ['j000000000001'])
        self.assertEqual(damaged.read_text(encoding='utf-8'), '{')
        self.assertEqual((auto / 'a000000000004.json').read_text(encoding='utf-8'), '{')
