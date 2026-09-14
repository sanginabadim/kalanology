"""Presentation-only template filters (numbers and prices).

The database always stores plain numbers; Persian digits exist only in the
rendered HTML. That is why the conversion lives here and not in the models.
"""

from django import template

register = template.Library()

ENGLISH_DIGITS = "0123456789"
PERSIAN_DIGITS = "۰۱۲۳۴۵۶۷۸۹"

# Phase 2 deliberately renders NO currency unit (currency is an open decision).
# When that decision is made, this is the single place to add the suffix.
DIGIT_TRANSLATION = str.maketrans(ENGLISH_DIGITS, PERSIAN_DIGITS)


@register.filter
def persian_digits(value):
    """Convert ASCII digits in ``value`` to Persian digits."""
    if value is None:
        return ""
    return str(value).translate(DIGIT_TRANSLATION)


@register.filter
def money(value):
    """Format a price with thousands separators and Persian digits.

    No currency unit is appended on purpose — see the note above.
    """
    if value is None or value == "":
        return ""
    return persian_digits(f"{value:,}")