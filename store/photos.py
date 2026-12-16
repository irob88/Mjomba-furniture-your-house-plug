"""Every uploaded photo is opened, turned upright, shrunk and saved as a fresh
JPEG. That rejects files that only pretend to be photos, and removes the GPS
position phones hide inside pictures."""
import io
import uuid

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from PIL import Image, ImageOps

MAX_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 60_000_000


def _jpeg(image, side, quality=82):
    copy = image.copy()
    copy.thumbnail((side, side), Image.LANCZOS)
    out = io.BytesIO()
    copy.save(out, 'JPEG', quality=quality, optimize=True, progressive=True)
    return ContentFile(out.getvalue(), name=f'{uuid.uuid4().hex}.jpg')


def clean_photo(upload):
    """Returns (large, thumbnail)."""
    if upload.size > MAX_BYTES:
        raise ValidationError('Each photo must be smaller than 12 MB.')
    try:
        upload.seek(0)
        image = Image.open(upload, formats=['JPEG', 'PNG', 'WEBP'])
        if image.width * image.height > MAX_PIXELS:
            raise ValidationError('That photo is too large. Please use a smaller one.')
        image = ImageOps.exif_transpose(image)
        if image.mode in ('RGBA', 'LA', 'P'):
            image = image.convert('RGBA')
            white = Image.new('RGB', image.size, 'white')
            white.paste(image, mask=image.split()[-1])
            image = white
        image = image.convert('RGB')
        return _jpeg(image, 1600), _jpeg(image, 640, 78)
    except ValidationError:
        raise
    except Exception as error:
        raise ValidationError('That file is not a photo we can read. Use a JPG, PNG or WebP.') from error


MAX_VIDEO = 50 * 1024 * 1024


def clean_video(upload):
    """Checks what the file really is, whatever its name says."""
    if upload.size > MAX_VIDEO:
        raise ValidationError('The video must be smaller than 50 MB. About 30 seconds is plenty.')
    upload.seek(0)
    head = upload.read(16)
    upload.seek(0)
    if head[4:8] == b'ftyp' and head[8:12] not in (b'heic', b'heix', b'mif1', b'msf1', b'avif'):
        kind = 'mov' if head[8:12] == b'qt  ' else 'mp4'
    elif head[:4] == b'\x1a\x45\xdf\xa3':
        kind = 'webm'
    else:
        raise ValidationError('That file is not a video we can use. Please upload an MP4, MOV or WebM.')
    upload.name = f'{uuid.uuid4().hex}.{kind}'
    return upload
