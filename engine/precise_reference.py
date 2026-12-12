"""Build NovelAI V5 Precise Reference requests without writing image data to disk."""
import copy
import hashlib
import io
import json
import math
import secrets

from PIL import Image

from .character_references import DEFAULT_STRENGTH, MAX_REFERENCES, validate_strength
from .image_preferences import DEFAULT_MODEL, MEDIUM_MODEL


# Match the V5 defaults for "Prefer same outfit" (off for character, on for both).
_CAPTIONS = {'character': 'character', 'character_style': 'character&style',
             'style': 'style', 'outfit': 'costume'}
# The V5 client uses 64px steps, up to 1024² pixels, with aspect ratios from 1:16 to 16:1.
# https://github.com/lwyq1209/mcp-for-novelai/blob/main/novelai/client/src/nai-dimensions.ts
_PORTRAIT = [(64 * (256 // n), 64 * n) for n in range(64, 15, -1)]
_SIZES = _PORTRAIT + [(h, w) for w, h in reversed(_PORTRAIT[:-1])]


def _prepare_png(data):
    """Convert a stored PNG to the nearest V5 aspect ratio, cropping about the centre."""
    if not isinstance(data, bytes) or not data:
        raise ValueError('참조 이미지의 PNG 데이터를 확인해 주세요.')
    try:
        with Image.open(io.BytesIO(data), formats=('PNG',)) as image:
            if image.width * image.height > 16_777_216 or image.is_animated:
                raise ValueError('참조 이미지의 크기와 정지 이미지 여부를 확인해 주세요.')
            aspect = math.log(image.width / image.height)
            w, h = min(_SIZES, key=lambda size: abs(math.log(size[0] / size[1]) - aspect))
            scale = max(w / image.width, h / image.height)
            rw, rh = int(image.width * scale + .5), int(image.height * scale + .5)
            left, top = (rw - w) // 2, (rh - h) // 2
            # Sample only the visible region. A panoramic source must not allocate
            # an enormous intermediate image just to discard the outer pixels.
            box = (left * image.width / rw, top * image.height / rh,
                   (left + w) * image.width / rw, (top + h) * image.height / rh)
            if image.mode not in ('RGB', 'RGBA') or 'transparency' in image.info:
                image = image.convert('RGBA')
            result = image.resize((w, h), Image.Resampling.LANCZOS, box=box)
            result.info.clear()
            buf = io.BytesIO()
            result.save(buf, format='PNG')
            return buf.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError('참조 PNG를 읽지 못했어요. 이미지를 다시 등록해 주세요.') from None


def apply_references(request, images):
    """Return a transport-only copy. Save the original request for local verification."""
    result = copy.deepcopy(request)
    if not images:
        return result
    if result.get('model') not in (DEFAULT_MODEL, MEDIUM_MODEL) or result.get('action') != 'generate':
        raise ValueError('캐릭터 참조는 NovelAI V5 Full 일반 생성에만 사용할 수 있어요.')
    params = result['parameters']
    if any(params.get(k) for k in ('image', 'mask', 'reference_image', 'reference_image_multiple',
                                   'director_reference_images', 'director_reference_images_cached')):
        raise ValueError('다른 이미지 입력 또는 바이브 전송과 캐릭터 참조를 함께 사용할 수 없어요.')
    if len(images) > MAX_REFERENCES:
        raise ValueError(f'페이지당 참조 이미지는 최대 {MAX_REFERENCES}장까지 사용할 수 있어요.')
    captions, pngs, strengths = [], [], []
    for ref in images:
        if not isinstance(ref, (tuple, list)) or len(ref) not in (2, 3):
            raise ValueError('참조 이미지와 강도를 확인해 주세요.')
        kind, data = ref[:2]
        if not isinstance(kind, str) or kind not in _CAPTIONS:
            raise ValueError('참조 이미지 유형을 확인해 주세요.')
        strengths.append(validate_strength(ref[2]) if len(ref) == 3 else DEFAULT_STRENGTH)
        captions.append(dict(caption=dict(base_caption=_CAPTIONS[kind], char_captions=[]), legacy_uc=False))
        pngs.append(_prepare_png(data))
    params.update(
        normalize_reference_strength_multiple=True,
        director_reference_images=pngs,
        director_reference_images_cached=[
            dict(data=f'director_ref_{i}', cache_secret_key=hashlib.sha256(png).hexdigest())
            for i, png in enumerate(pngs)],
        director_reference_descriptions=captions,
        director_reference_strength_values=strengths,
        director_reference_secondary_strength_values=[0] * len(pngs),
        director_reference_information_extracted=[1] * len(pngs))
    return result


def encode_request(request):
    """Return (body, content type) for the direct /ai/generate-image ZIP endpoint."""
    params = request['parameters'].copy()
    pngs = params.pop('director_reference_images', None)
    cached = params.get('director_reference_images_cached')
    if not pngs and not cached:
        return json.dumps(request).encode('utf-8'), 'application/json'
    if not pngs or not cached or len(pngs) != len(cached):
        raise ValueError('참조 이미지와 전송 목록이 일치하지 않아요.')
    # The ZIP endpoint resolves each cached entry by multipart field name.
    # https://github.com/lwyq1209/mcp-for-novelai/blob/main/novelai/client/electron/ipc/nai.ts
    boundary = '----NAIMangaMaker' + secrets.token_hex(16)
    payload = json.dumps(dict(request, parameters=params), ensure_ascii=False, separators=(',', ':'))
    parts = [(f'--{boundary}\r\nContent-Disposition: form-data; name="request"\r\n'
              'Content-Type: application/json\r\n\r\n').encode(), payload.encode('utf-8')]
    for i, png in enumerate(pngs):
        parts.extend([(f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="director_ref_{i}"; '
                       'filename="blob"\r\nContent-Type: image/png\r\n\r\n').encode(), png])
    parts.append(f'\r\n--{boundary}--\r\n'.encode())
    return b''.join(parts), 'multipart/form-data; boundary=' + boundary
