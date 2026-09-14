"""Small helpers for the catalog app: slugs, upload paths and image checks."""

import os
import uuid

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.text import slugify

# File extensions accepted for product images.
ALLOWED_IMAGE_EXTENSIONS = ["jpg", "jpeg", "png", "webp"]

# 5 MB: a normal phone photo (3-8 MP JPEG) is roughly 1.5-4 MB, so this accepts
# real uploads while still blocking abusive file sizes.
# Note: Django's DATA_UPLOAD_MAX_MEMORY_SIZE does NOT apply to file uploads,
# so the limit has to be enforced by us.
MAX_IMAGE_SIZE_BYTES = 5 * 1024 * 1024


def validate_image_size(uploaded_file):
    """Reject uploads larger than ``MAX_IMAGE_SIZE_BYTES``.

    Registered as a *field* validator, so it runs wherever Django validates
    fields (admin/forms/full_clean), not only in ``Model.clean()``.
    """
    size = getattr(uploaded_file, "size", None)
    if size is not None and size > MAX_IMAGE_SIZE_BYTES:
        max_mb = MAX_IMAGE_SIZE_BYTES // (1024 * 1024)
        raise ValidationError(f"حجم تصویر نباید بیشتر از {max_mb} مگابایت باشد.")


def build_unique_slug(instance, source, *, max_length, slug_field="slug"):
    """Return a unique, unicode-aware slug for ``instance``.

    Persian text is preserved (``slugify(..., allow_unicode=True)``); on
    collision a numeric suffix is appended: ``slug``, ``slug-2``, ``slug-3``.
    """
    base = slugify(source or "", allow_unicode=True).strip("-")
    if not base:
        base = uuid.uuid4().hex[:8]
    base = base[:max_length]

    queryset = instance.__class__._default_manager.all()
    if instance.pk is not None:
        # ``exclude(pk=None)`` raises ValueError, so only exclude saved rows.
        queryset = queryset.exclude(pk=instance.pk)

    candidate = base
    counter = 2
    while queryset.filter(**{slug_field: candidate}).exists():
        suffix = f"-{counter}"
        candidate = f"{base[: max_length - len(suffix)]}{suffix}"
        counter += 1
    return candidate


def _build_image_path(filename, kind):
    """Build ``products/<kind>/<year>/<month>/<uuid>.<ext>``.

    The user supplied name is never reused: the file is renamed to a random
    UUID, which prevents overwriting existing files and path traversal.
    """
    extension = os.path.splitext(filename)[1].lower().lstrip(".")
    if extension not in ALLOWED_IMAGE_EXTENSIONS:
        extension = "jpg"
    now = timezone.now()
    return f"products/{kind}/{now:%Y/%m}/{uuid.uuid4().hex}.{extension}"


def product_main_image_upload_to(instance, filename):
    """Upload path for ``Product.main_image``."""
    return _build_image_path(filename, "main")


def product_gallery_image_upload_to(instance, filename):
    """Upload path for ``ProductImage.image``."""
    return _build_image_path(filename, "gallery")