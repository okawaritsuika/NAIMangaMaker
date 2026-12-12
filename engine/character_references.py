"""Local, content-addressed reference images and per-character links."""
import base64
import hashlib
import io
from pathlib import Path
import re
import uuid


MAX_UPLOAD_BYTES = 12 * 1024 * 1024  # Includes JSON and base64.
MAX_REFERENCES = 16
DEFAULT_STRENGTH = 1
TYPES = ('character', 'character_style', 'style', 'outfit')
IMAGE_ID = re.compile(r'[0-9a-f]{64}')
FORMATS = {'image/png': 'PNG', 'image/jpeg': 'JPEG', 'image/webp': 'WEBP'}


class _InvalidSizeOrFrames(ValueError):
    pass


def _image_id(value):
    if not isinstance(value, str) or not IMAGE_ID.fullmatch(value):
        raise ValueError('참조 이미지 번호가 올바르지 않아요.')
    return value


def validate_strength(value):
    if type(value) not in (int, float) or not 0 <= value <= 5:
        raise ValueError('참조 강도는 0~5 사이의 숫자로 입력해 주세요.')
    return value


def validate_references(value):
    """Accept metadata only. Never infer consent to send an image."""
    if not isinstance(value, list) or len(value) > MAX_REFERENCES:
        raise ValueError(f'인물별 참조 이미지는 최대 {MAX_REFERENCES}장까지 등록할 수 있어요.')
    rows, seen = [], set()
    for row in value:
        if (not isinstance(row, dict) or set(row) - {'strength'} != {'id', 'type', 'enabled'}
                or row['type'] not in TYPES or type(row['enabled']) is not bool):
            raise ValueError('참조 이미지의 유형과 사용 여부를 확인해 주세요.')
        image_id = _image_id(row['id'])
        key = (image_id, row['type'])
        if key in seen:
            raise ValueError('같은 인물에 같은 이미지와 참조 유형을 중복 등록할 수 없어요.')
        seen.add(key)
        item = dict(id=image_id, type=row['type'], enabled=row['enabled'])
        if 'strength' in row:
            item['strength'] = validate_strength(row['strength'])
        rows.append(item)
    return rows


def _png(value):
    from PIL import Image, ImageOps
    if not isinstance(value, str) or len(value) > MAX_UPLOAD_BYTES:
        raise ValueError('참조 이미지 파일은 9 MiB 미만으로 선택해 주세요.')
    header, _, encoded = value.partition(',')
    mime = header.removeprefix('data:').removesuffix(';base64')
    if mime not in FORMATS or header != f'data:{mime};base64':
        raise ValueError('PNG, JPEG, WebP 정지 이미지를 선택해 주세요.')
    try:
        raw = base64.b64decode(encoded, validate=True)
        with Image.open(io.BytesIO(raw), formats=[FORMATS[mime]]) as source:
            w, h = source.size
            if max(w, h) > 8192 or w * h > 16_777_216:
                raise _InvalidSizeOrFrames('참조 이미지는 한 변 8,192픽셀, 전체 16,777,216픽셀 이하여야 해요.')
            if getattr(source, 'n_frames', 1) != 1:
                raise _InvalidSizeOrFrames('애니메이션 대신 정지 이미지 한 장을 선택해 주세요.')
            source.verify()
        with Image.open(io.BytesIO(raw), formats=[FORMATS[mime]]) as source:
            source.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            image = ImageOps.exif_transpose(source).convert('RGBA')
            # A fresh opaque canvas drops EXIF, text chunks and NovelAI alpha metadata.
            canvas = Image.new('RGBA', image.size, 'white')
            canvas.alpha_composite(image)
            buf = io.BytesIO()
            canvas.convert('RGB').save(buf, format='PNG')
            return buf.getvalue()
    except _InvalidSizeOrFrames:
        raise
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ValueError('참조 이미지를 읽지 못했어요. 올바른 PNG, JPEG, WebP 파일을 선택해 주세요.') from None


def _path(directory, image_id):
    folder = Path(directory).resolve() / '_character_references'
    path = folder / (_image_id(image_id) + '.png')
    if folder.resolve() != folder or path.resolve() != path:
        raise ValueError('참조 이미지 저장 경로를 확인해 주세요.')
    return path


def store_image(directory, image):
    data = _png(image)
    image_id = hashlib.sha256(data).hexdigest()
    path = _path(directory, image_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('xb') as stream:
            stream.write(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return image_id


def load_image(directory, image_id):
    path = _path(directory, image_id)
    try:
        with path.open('rb') as stream:
            data = stream.read(16 * 1024 * 1024 + 1)
    except OSError:
        raise ValueError('참조 이미지를 찾지 못했어요. 다시 등록해 주세요.') from None
    if len(data) > 16 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != image_id:
        raise ValueError('저장한 참조 이미지가 달라졌어요. 다시 등록해 주세요.')
    return data
