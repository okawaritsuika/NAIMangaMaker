"""Offline PNG verification and saved-response recovery regressions."""
import copy
import gzip
import io
import json
import struct
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from engine.forced_infill_delivery import payload, read, save
from engine.iterative_comic_render import _digest, build_settings, render_page
from engine.iterative_comic_server import App
from engine.single_page_five import verify_rendered
from test_story_fixture import DemoWorkbench


def float32(value):
    return struct.unpack('f', struct.pack('f', value))[0]


def metadata(settings):
    body = payload(settings)
    actual = copy.deepcopy(body['parameters'])
    actual['prompt'] = body['input']
    actual['uc'] = actual.pop('negative_prompt')
    return actual


def png_bytes(settings, actual):
    """Encode the same x-then-y gzip alpha carrier read by read_alpha."""
    raw = json.dumps({'Comment': json.dumps(actual)}).encode('utf-8')
    compressed = gzip.compress(raw)
    carrier = b'stealth_pngcomp' + (len(compressed) * 8).to_bytes(4, 'big') + compressed
    bits = np.unpackbits(np.frombuffer(carrier, dtype=np.uint8))
    width, height = settings['width'], settings['height']
    if len(bits) > width * height:
        raise AssertionError('Fixture metadata exceeds the alpha carrier')
    alpha = np.full((width, height), 255, dtype=np.uint8)
    alpha.reshape(-1)[:len(bits)] = 254 | bits
    pixels = np.full((height, width, 4), 255, dtype=np.uint8)
    pixels[:, :, 3] = alpha.T
    image = Image.fromarray(pixels)
    output = io.BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()


def response_zip(png):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('image_0.png', png)
    return output.getvalue()


class RenderMetadataTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        centers = [dict(x=.3, y=.7)]
        self.settings = dict(prompt='A sunny garden', uc='blur', seed=123,
            width=256, height=256, steps=23, scale=5.1, cfg_rescale=.24,
            uncond_scale=.2, sampler='k_euler_ancestral', noise_schedule='karras',
            v4_prompt=dict(caption=dict(base_caption='A sunny garden',
                char_captions=[dict(char_caption='An adult gardener', centers=centers)]),
                use_coords=True, use_order=True),
            v4_negative_prompt=dict(caption=dict(base_caption='blur',
                char_captions=[dict(char_caption='', centers=copy.deepcopy(centers))]),
                legacy_uc=False))

    def verify(self, actual):
        image = self.folder / 'page.png'
        request = self.folder / 'request.json'
        image.write_bytes(png_bytes(self.settings, actual))
        save(request, payload(self.settings))
        return verify_rendered(image, self.settings, request)

    def test_float32_generation_parameters_verify_with_recorded_rounding(self):
        actual = metadata(self.settings)
        expected = []
        for field in ('scale', 'cfg_rescale', 'uncond_scale'):
            requested = actual[field]
            actual[field] = float32(requested)
            expected.append(dict(field=field, requested=requested, returned=actual[field]))
        result = self.verify(actual)
        self.assertTrue(result['settings_verified'])
        self.assertEqual(expected, result['parameter_rounding'])

    def test_exact_parameters_have_no_rounding(self):
        result = self.verify(metadata(self.settings))
        self.assertEqual([], result['parameter_rounding'])
        self.assertEqual([], result['coordinate_rounding'])

    def test_character_coordinate_float32_rounding_is_still_supported(self):
        actual = metadata(self.settings)
        for field in ('v4_prompt', 'v4_negative_prompt'):
            center = actual[field]['caption']['char_captions'][0]['centers'][0]
            center.update({axis: float32(value) for axis, value in center.items()})
        result = self.verify(actual)
        self.assertTrue(result['settings_verified'])
        self.assertEqual(4, len(result['coordinate_rounding']))
        self.assertEqual([], result['parameter_rounding'])

    def test_material_parameter_changes_fail(self):
        for field in ('scale', 'cfg_rescale', 'uncond_scale'):
            with self.subTest(field=field):
                actual = metadata(self.settings)
                actual[field] += .01
                with self.assertRaises(ValueError):
                    self.verify(actual)

    def test_nonfinite_and_boolean_parameters_fail_even_when_equal_to_zero_or_one(self):
        for field in ('scale', 'cfg_rescale', 'uncond_scale'):
            for value in (float('nan'), float('inf'), -float('inf'), False, True):
                with self.subTest(field=field, value=value):
                    self.settings[field] = 1.0 if value is True else 0.0
                    actual = metadata(self.settings)
                    actual[field] = value
                    with self.assertRaises(ValueError):
                        self.verify(actual)

    def test_discrete_generation_settings_and_prompt_changes_fail(self):
        for field, value in (('seed', 124), ('steps', 24), ('width', 512), ('prompt', 'A different scene'),
                             ('sampler', 'k_euler'), ('noise_schedule', 'native')):
            with self.subTest(field=field):
                actual = metadata(self.settings)
                actual[field] = value
                with self.assertRaises(ValueError):
                    self.verify(actual)

    def test_saved_request_must_match_the_expected_settings(self):
        image = self.folder / 'page.png'
        request = self.folder / 'request.json'
        image.write_bytes(png_bytes(self.settings, metadata(self.settings)))
        changed = payload(self.settings)
        changed['parameters']['seed'] += 1
        save(request, changed)
        with self.assertRaises((AssertionError, ValueError)):
            verify_rendered(image, self.settings, request)

    def page(self):
        workbench = DemoWorkbench(self.folder / 'data')
        project = workbench.create(dict(seed='Tend a small garden', count=1, dialogue='none'))
        project = workbench.page(project['id'], dict(panel_ids=[project['panels'][0]['id']]))
        return project, project['pages'][0]

    def test_first_response_accepts_rounded_metadata_and_completes_attempt(self):
        project, page = self.page()
        settings, _ = build_settings(project, page)
        actual = metadata(settings)
        actual['cfg_rescale'] = float32(actual['cfg_rescale'])
        png = png_bytes(settings, actual)
        archive = response_zip(png)
        def transport(request, **kwargs):
            if request.full_url.endswith('/user/subscription'):
                return io.BytesIO(json.dumps(dict(active=True, tier=3,
                    usage=dict(percent=80))).encode('utf-8'))
            self.assertEqual('https://image.novelai.net/ai/generate-image', request.full_url)
            return io.BytesIO(archive)
        target = self.folder / 'render'
        with patch('urllib.request.urlopen', side_effect=transport) as network:
            result = render_page(project, page, target, 'offline-test-key')
        self.assertEqual(2, network.call_count)
        self.assertFalse(result['reused'])
        self.assertTrue(result['settings_verified'])
        self.assertEqual(png, (target / 'page.png').read_bytes())
        self.assertEqual('complete', read(target / 'attempt.json')['status'])

    def test_saved_failed_response_is_verified_without_another_request(self):
        project, page = self.page()
        settings, audit = build_settings(project, page)
        actual = metadata(settings)
        actual['cfg_rescale'] = float32(actual['cfg_rescale'])
        png = png_bytes(settings, actual)
        target = self.folder / 'render'
        target.mkdir()
        save(target / 'settings.json', settings)
        save(target / 'audit.json', audit)
        save(target / 'binding.json', dict(source_sha256=audit['source_sha256'],
            settings_sha256=_digest(settings)))
        save(target / 'request.json', payload(settings))
        save(target / 'attempt.json', dict(status='uncertain', automatic_retry=False,
            error_type='ValueError'))
        (target / 'page.png').write_bytes(png)
        (target / 'response.zip').write_bytes(response_zip(png))
        with patch('urllib.request.urlopen', side_effect=AssertionError('Recovery must stay offline')) as network:
            result = render_page(project, page, target, '')
        network.assert_not_called()
        self.assertTrue(result['reused'])
        self.assertTrue(result['settings_verified'])
        self.assertEqual(png, (target / 'page.png').read_bytes())
        self.assertEqual('cfg_rescale', result['parameter_rounding'][0]['field'])
        self.assertEqual('complete', read(target / 'attempt.json')['status'])

    def wait_job(self, app, job_id):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with app.lock:
                job = app.get_job(job_id)
                if job['status'] in ('complete', 'failed') and job['project_id'] not in app.active:
                    return copy.deepcopy(job)
            time.sleep(.01)
        self.fail('Offline render job did not finish')

    def failed_render_job(self, *, changed_seed=False):
        workbench = DemoWorkbench(self.folder / 'app-data')
        project = workbench.create(dict(seed='Tend a small garden', count=1, dialogue='none'))
        project = workbench.page(project['id'], dict(panel_ids=[project['panels'][0]['id']]))
        app = App(workbench)
        self.addCleanup(app.pool.shutdown, wait=True)
        def transport(request, **kwargs):
            if request.full_url.endswith('/user/subscription'):
                return io.BytesIO(json.dumps(dict(active=True, tier=3,
                    usage=dict(percent=80))).encode('utf-8'))
            self.assertEqual('https://image.novelai.net/ai/generate-image', request.full_url)
            body = json.loads(request.data)
            actual = copy.deepcopy(body['parameters'])
            actual['prompt'] = body['input']
            actual['uc'] = actual.pop('negative_prompt')
            actual['cfg_rescale'] = float32(actual['cfg_rescale'])
            if changed_seed:
                actual['seed'] += 1
            return io.BytesIO(response_zip(png_bytes(body['parameters'], actual)))
        with patch.object(app.workbench, 'image_key_provider', return_value='offline-test-key'), \
                patch('urllib.request.urlopen', side_effect=transport) as network, \
                patch('engine.iterative_comic_render.verify_rendered',
                      side_effect=ValueError('Rendered metadata differs at cfg_rescale')):
            job_id = app.job('render', {}, project['id'], project['pages'][0]['id'])['job_id']
            job = self.wait_job(app, job_id)
        self.assertEqual('failed', job['status'])
        self.assertEqual(2, network.call_count)
        folder = app.workbench.folder(project['id']) / job['stage_folder']
        self.assertTrue((folder / 'page.png').exists())
        return app, job, folder

    def test_ui_retry_reuses_received_image_after_metadata_fix(self):
        app, failed, folder = self.failed_render_job()
        original_png = (folder / 'page.png').read_bytes()
        original_seed = read(folder / 'settings.json')['seed']
        with patch.object(app.workbench, 'image_key_provider',
                          side_effect=AssertionError('Recovery must not request credentials')) as credentials, \
                patch('urllib.request.urlopen',
                      side_effect=AssertionError('Recovery must not request another image')) as network:
            retried = app.retry(failed['id'])['job_id']
            complete = self.wait_job(app, retried)
        self.assertEqual('complete', complete['status'], complete.get('message'))
        credentials.assert_not_called()
        network.assert_not_called()
        self.assertEqual(failed['stage_folder'], complete['stage_folder'])
        self.assertEqual(original_png, (folder / 'page.png').read_bytes())
        self.assertEqual(original_seed, read(folder / 'settings.json')['seed'])
        self.assertEqual('complete', read(folder / 'attempt.json')['status'])
        project = app.workbench.load(failed['project_id'])
        page = next(page for page in project['pages'] if page['id'] == failed['target_id'])
        self.assertEqual('rendered', page['status'])
        self.assertEqual(1, len(page['renders']))
        self.assertEqual(original_seed, page['seed'])

    def test_ui_retry_archives_still_invalid_image_before_explicit_new_request(self):
        app, failed, folder = self.failed_render_job(changed_seed=True)
        original_png = (folder / 'page.png').read_bytes()
        def transport(request, **kwargs):
            if request.full_url.endswith('/user/subscription'):
                return io.BytesIO(json.dumps(dict(active=True, tier=3,
                    usage=dict(percent=80))).encode('utf-8'))
            self.assertEqual('https://image.novelai.net/ai/generate-image', request.full_url)
            body = json.loads(request.data)
            actual = copy.deepcopy(body['parameters'])
            actual['prompt'] = body['input']
            actual['uc'] = actual.pop('negative_prompt')
            return io.BytesIO(response_zip(png_bytes(body['parameters'], actual)))
        with patch.object(app.workbench, 'image_key_provider', return_value='offline-test-key') as credentials, \
                patch('urllib.request.urlopen', side_effect=transport) as network:
            retried = app.retry(failed['id'])['job_id']
            complete = self.wait_job(app, retried)
        self.assertEqual('complete', complete['status'], complete.get('message'))
        self.assertEqual(1, credentials.call_count)
        self.assertEqual(2, network.call_count)
        archived = app.workbench.folder(failed['project_id']) / app.get_job(failed['id'])['archived_response']
        self.assertEqual(original_png, (archived / 'page.png').read_bytes())
        self.assertNotEqual(original_png, (folder / 'page.png').read_bytes())
        self.assertEqual('complete', read(folder / 'attempt.json')['status'])


if __name__ == '__main__':
    unittest.main()
