"""Small helpers for the suppliers app: slug generation only."""

import uuid

from django.utils.text import slugify


def build_unique_slug(instance, source, *, max_length, slug_field="slug"):
    """Return a unique, unicode-aware slug for ``instance``.

    Persian text is preserved (``slugify(..., allow_unicode=True)``); on
    collision a numeric suffix is appended: ``slug``, ``slug-2``, ``slug-3``.

    Duplicated on purpose (the same helper lives in ``apps.catalog.utils``):
    a cross-app import would couple the two domains for ~10 lines of code.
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