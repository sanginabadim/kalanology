"""Watermark product images with the official Kalanology logo (Phase 15-A).

Pure Pillow helpers plus one hook (``prepare_image_for_save``) that the
catalog models call from their ``save()`` methods. Every image entering the
catalog through any path — the Django admin upload today, the future
Shopisho auto-import tomorrow — passes the same choke point, so watermarking
cannot be skipped by accident.

Guarantees:

* the official logo (``static/img/logo.jpg``) is the only artwork used — no
  synthetic logo is ever generated;
* the uploaded/original file is never overwritten: the watermarked output is
  written to a *separate* storage file whose name carries
  :data:`WATERMARK_MARKER`;
* processing runs only when the image field actually changed, and a stored
  file that already carries the marker is never processed again;
* any failure raises ``ValidationError`` *before* the model row is written,
  so an unwatermarked image can never become the published one.
"""

import io
import logging
import os
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from PIL import Image, ImageOps

logger = logging.getLogger("catalog.watermark")

# --- tuning constants (confirmed decisions of Phase 15-A) --------------------
WATERMARK_MARKER = "_wm"
WATERMARK_WIDTH_RATIO = 0.20  # logo is ~20% of the host image width
WATERMARK_MARGIN_RATIO = 0.03  # ~3% of the host image width from the edges
WATERMARK_OPACITY = 0.32  # ~32% alpha of the logo artwork
WATERMARK_CORNER = "bottom-right"

_LOGO_RELATIVE_PATH = ("static", "img", "logo.jpg")

# source extension -> Pillow encoder; matches the project's field validators
_PIL_FORMAT_BY_EXTENSION = {
    "jpg": "JPEG",
    "jpeg": "JPEG",
    "png": "PNG",
    "webp": "WEBP",
}

# The official logo is immutable; load and convert it once per process.
_logo_rgba_cache = None


def logo_path():
    """Absolute path of the official site logo."""
    return Path(settings.BASE_DIR).joinpath(*_LOGO_RELATIVE_PATH)


def _load_logo():
    """Return the official logo as an RGBA ``Image`` (cached, copy per call)."""
    global _logo_rgba_cache
    if _logo_rgba_cache is None:
        path = logo_path()
        if not path.is_file():
            raise ValidationError("فایل لوگوی رسمی برای واترمارک پیدا نشد.")
        try:
            logo = Image.open(path)
            logo.load()
        except Exception as exc:  # noqa: BLE001 — fail closed, any decoder error
            raise ValidationError("فایل لوگوی رسمی قابل بازکردن نیست.") from exc
        _logo_rgba_cache = logo.convert("RGBA")
    return _logo_rgba_cache.copy()


def _apply_opacity(logo, opacity=WATERMARK_OPACITY):
    """Return a copy of ``logo`` with its alpha channel scaled by ``opacity``."""
    alpha = logo.getchannel("A").point(lambda value: int(value * opacity))
    logo.putalpha(alpha)
    return logo


def _compose(host, logo):
    """Paste the scaled logo onto the bottom-right of ``host`` (RGBA canvas)."""
    target_width = max(1, round(host.width * WATERMARK_WIDTH_RATIO))
    ratio = target_width / logo.width
    target_height = max(1, round(logo.height * ratio))
    # Extremely wide/short hosts: never let the logo outgrow the canvas.
    if target_height > host.height:
        scale = host.height / logo.height
        target_width = max(1, round(logo.width * scale))
        target_height = max(1, round(logo.height * scale))
    scaled = logo.resize((target_width, target_height), Image.LANCZOS)

    margin = round(host.width * WATERMARK_MARGIN_RATIO)
    x = max(0, host.width - target_width - margin)
    y = max(0, host.height - target_height - margin)
    host.alpha_composite(scaled, (x, y))
    return host


def watermark_image(source_bytes, extension):
    """Return the watermarked bytes for one encoded image.

    The host image's dimensions and aspect ratio are preserved; EXIF
    orientation is normalised first; PNG/WebP transparency is kept.
    Raises ``ValidationError`` for anything unreadable or unsupported.
    """
    pil_format = _PIL_FORMAT_BY_EXTENSION.get(extension)
    if pil_format is None:
        raise ValidationError("فرمت تصویر برای واترمارک پشتیبانی نمی‌شود.")

    try:
        image = Image.open(io.BytesIO(source_bytes))
        image.load()
    except Exception as exc:  # noqa: BLE001 — any decoder failure
        raise ValidationError("فایل تصویر قابل بازکردن نیست.") from exc

    image = ImageOps.exif_transpose(image)
    has_alpha = (
        image.mode in ("RGBA", "LA")
        or (image.mode == "P" and "transparency" in image.info)
    )

    canvas = _compose(image.convert("RGBA"), _apply_opacity(_load_logo()))

    if pil_format == "JPEG":
        # JPEG cannot carry alpha; flatten onto the canvas' RGB values.
        output = canvas.convert("RGB")
        save_kwargs = {"format": "JPEG", "quality": 85, "optimize": True}
    elif pil_format == "PNG":
        output = canvas if has_alpha else canvas.convert("RGB")
        save_kwargs = {"format": "PNG", "optimize": True}
    else:  # WEBP
        output = canvas if has_alpha else canvas.convert("RGB")
        save_kwargs = {"format": "WEBP", "quality": 85, "method": 6}

    buffer = io.BytesIO()
    output.save(buffer, **save_kwargs)
    return buffer.getvalue()


def _output_name(existing_name, extension):
    """``<dir>/<stem>_wm.<ext>`` — a sibling file of the original upload."""
    # ``FileField.generate_filename`` normpaths on Windows, so the reference
    # may arrive with backslashes; media names in this project are always
    # slash-separated (that is also what ``storage.save`` returns).
    directory, _, basename = existing_name.replace("\\", "/").rpartition("/")
    stem = os.path.splitext(basename)[0]
    filename = f"{stem}{WATERMARK_MARKER}.{extension}"
    return f"{directory}/{filename}" if directory else filename


def _field_changed(instance, field_name):
    """True when the image field differs from what the database holds."""
    if instance.pk is None:
        return True
    stored = (
        instance.__class__.objects.filter(pk=instance.pk)
        .values_list(field_name, flat=True)
        .first()
    )
    return (getattr(instance, field_name).name or "") != (stored or "")

def prepare_image_for_save(instance, field_name):
    """Watermark ``instance.field_name`` if (and only if) it changed.

    Returns the storage name of a *newly created* watermarked output file
    (or ``None`` when nothing was processed). On success the field is
    re-pointed at the output; the original upload is left untouched in
    storage when it was already committed there (admin uploads), and never
    reaches storage at all when it was assigned programmatically (imports).

    Callers must persist the row right after this returns and, if the save
    fails, pass the returned name to :func:`discard_output`.
    """
    field_file = getattr(instance, field_name)
    name = field_file.name or ""
    if not name:
        return None
    stem = os.path.splitext(os.path.basename(name))[0]
    if WATERMARK_MARKER in stem:
        # Defensive: an already-watermarked file is never processed again.
        return None
    if not _field_changed(instance, field_name):
        # Plain re-save — the stored image did not change.
        return None

    # Django's real flag is ``_committed``; an already-stored file (admin
    # upload, ``FieldFile.save``) differs from a not-yet-stored assignment.
    committed = getattr(field_file, "_committed", True)
    try:
        source_bytes = field_file.read()
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(
            {field_name: "فایل تصویر قابل خواندن نیست؛ واترمارک انجام نشد."}
        ) from exc
    finally:
        try:
            field_file.close()
        except Exception:  # noqa: BLE001 — best effort, never mask the error
            pass

    extension = os.path.splitext(os.path.basename(name))[1].lower().lstrip(".")
    try:
        data = watermark_image(source_bytes, extension)
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001 — Pillow/storage surprises
        raise ValidationError(
            {field_name: "پردازش واترمارک تصویر با خطا مواجه شد؛ تصویر ثبت نشد."}
        ) from exc

    # Imported suppliers may ship files bigger than our own limit.
    from .utils import MAX_IMAGE_SIZE_BYTES  # local import avoids a cycle

    if len(data) > MAX_IMAGE_SIZE_BYTES:
        raise ValidationError(
            {field_name: "حجم خروجی واترمارک از حد مجاز بیشتر است؛ تصویر ثبت نشد."}
        )

    # A not-yet-stored upload has not passed through ``upload_to`` yet:
    # build the final reference so the watermark output lands where the
    # original *would* have been stored (same directory, ``_wm`` sibling).
    final_reference = (
        name if committed else field_file.field.generate_filename(instance, name)
    )
    try:
        saved = field_file.storage.save(
            _output_name(final_reference, extension), ContentFile(data)
        )
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(
            {field_name: "ذخیره فایل واترمارک‌شده ممکن نشد؛ تصویر ثبت نشد."}
        ) from exc

    field_file.name = saved
    field_file._committed = True  # noqa: SLF001 — stable Django FieldFile contract
    return saved


def discard_output(storage, name):
    """Best-effort cleanup of a watermark output whose ``save()`` failed."""
    if not name:
        return
    try:
        storage.delete(name)
    except Exception:  # noqa: BLE001 — cleanup must never mask the real error
        logger.warning("watermark: could not delete orphan output %s", name)
