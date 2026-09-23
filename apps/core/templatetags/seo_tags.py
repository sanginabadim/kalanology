"""Template tags for SEO output (Phase 13B)."""

import json

from django import template
from django.core.serializers.json import DjangoJSONEncoder
from django.utils.safestring import mark_safe

register = template.Library()


@register.filter(name="json_ld")
def json_ld(value):
    """Serialise a JSON-LD document for ``<script type="application/ld+json">``.

    ``&``, ``<`` and ``>`` are written as ``\\uXXXX`` escapes — the same idea as
    Django's own ``json_script`` — so a product title or description can never
    break out of the script element while the document stays valid JSON.
    ``DjangoJSONEncoder`` keeps ``Decimal``/date values serialisable.
    """
    text = json.dumps(value, cls=DjangoJSONEncoder, ensure_ascii=False)
    for character, escape in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e")):
        text = text.replace(character, escape)
    return mark_safe(text)
