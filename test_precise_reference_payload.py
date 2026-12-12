import copy
from email import policy
from email.parser import BytesParser
import hashlib
import io
import json
import unittest

from PIL import Image, PngImagePlugin

from engine.image_preferences import DEFAULT_MODEL, MEDIUM_MODEL
from engine.precise_reference import apply_references, encode_request


def _request():
    return dict(input='만화 한 페이지', model=DEFAULT_MODEL, action='generate',
                parameters=dict(width=832, height=1216, n_samples=1, seed=123,
                                v4_prompt=dict(caption=dict(char_captions=[]))))


def _png(size=(64, 64), color='red'):
    buf = io.BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text('Comment', 'metadata-not-for-transmission')
    Image.new('RGB', size, color).save(buf, format='PNG', pnginfo=metadata)
    return buf.getvalue()


class PreciseReferencePayloadTests(unittest.TestCase):
    def test_all_four_types_sent_as_ordered_png_parts(self):
        request = _request()
        expected = copy.deepcopy(request)
        images = [('character', _png((100, 150), 'red')), ('character_style', _png((150, 100), 'blue')),
                  ('style', _png((60, 60), 'green')), ('outfit', _png((80, 80), 'yellow'))]
        prepared = apply_references(request, images)
        body, content_type = encode_request(prepared)
        self.assertEqual(request, expected)
        self.assertNotIn(b'metadata-not-for-transmission', body)
        message = BytesParser(policy=policy.default).parsebytes(
            f'Content-Type: {content_type}\r\n\r\n'.encode() + body)
        parts = list(message.iter_parts())
        self.assertEqual(message.get_content_type(), 'multipart/form-data')
        self.assertEqual([p.get_param('name', header='Content-Disposition') for p in parts],
                         ['request'] + [f'director_ref_{i}' for i in range(4)])
        self.assertEqual(parts[0].get_content_type(), 'application/json')
        payload = json.loads(parts[0].get_payload(decode=True))
        self.assertEqual(payload['input'], request['input'])
        params = payload['parameters']
        self.assertEqual(params['seed'], 123)
        self.assertNotIn('director_reference_images', params)
        self.assertTrue(params['normalize_reference_strength_multiple'])
        self.assertEqual(params['director_reference_descriptions'], [
            dict(caption=dict(base_caption=kind, char_captions=[]), legacy_uc=False)
            for kind in ('character', 'character&style', 'style', 'costume')])
        self.assertEqual(params['director_reference_strength_values'], [1] * 4)
        self.assertEqual(params['director_reference_secondary_strength_values'], [0] * 4)
        self.assertEqual(params['director_reference_information_extracted'], [1] * 4)
        sizes = [(832, 1216), (1216, 832), (1024, 1024), (1024, 1024)]
        colors = [(255, 0, 0), (0, 0, 255), (0, 128, 0), (255, 255, 0)]
        for i, part in enumerate(parts[1:]):
            self.assertEqual(part.get_filename(), 'blob')
            self.assertEqual(part.get_content_type(), 'image/png')
            data = part.get_payload(decode=True)
            self.assertEqual(params['director_reference_images_cached'][i],
                             dict(data=f'director_ref_{i}', cache_secret_key=hashlib.sha256(data).hexdigest()))
            with Image.open(io.BytesIO(data)) as image:
                self.assertEqual(image.format, 'PNG')
                self.assertEqual(image.size, sizes[i])
                self.assertEqual(image.getpixel((0, 0)), colors[i])

    def test_empty_keeps_identical_json_and_independent_copy(self):
        request = _request()
        prepared = apply_references(request, [])
        self.assertEqual(encode_request(prepared), (json.dumps(request).encode(), 'application/json'))
        prepared['parameters']['v4_prompt']['caption']['char_captions'].append('edit')
        self.assertEqual(request, _request())

    def test_strengths_keep_attachment_order_and_legacy_defaults(self):
        image = _png()
        refs = [('character', image, 0), ('style', image, 0.27), ('outfit', image, 5), ('style', image)]
        params = apply_references(_request(), refs)['parameters']
        self.assertEqual(params['director_reference_strength_values'], [0, 0.27, 5, 1])
        self.assertEqual(params['director_reference_secondary_strength_values'], [0] * 4)
        for invalid in (None, True, '2.0', 5.001, -1, float('nan'), float('inf')):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                apply_references(_request(), [('style', image, invalid)])

    def test_medium_preserves_all_entries_and_rejects_missing_parts(self):
        request = dict(_request(), model=MEDIUM_MODEL)
        image = _png()
        prepared = apply_references(request, [('style', image), ('outfit', image)])
        params = prepared['parameters']
        self.assertEqual(len(params['director_reference_images_cached']), 2)
        self.assertEqual(prepared['model'], MEDIUM_MODEL)
        params.pop('director_reference_images')
        with self.assertRaises(ValueError):
            encode_request(prepared)

    def test_refuses_invalid_or_incompatible_input(self):
        image = _png()
        refs = [('character', image)]
        cases = [(_request(), [('other', image)]), (_request(), [('style', b'bad')]),
                 (_request(), refs * 17), (dict(_request(), action='infill'), refs),
                 (dict(_request(), model='nai-diffusion-4-5-full'), refs),
                 (dict(_request(), parameters={'reference_image_multiple': ['foo']}), refs)]
        for request, images in cases:
            with self.subTest(action=request['action'], model=request['model'], count=len(images)):
                with self.assertRaises(ValueError):
                    apply_references(request, images)
