"""Presentation-only template filters (numbers and prices).

The database always stores plain numbers; Persian digits exist only in the
rendered HTML. That is why the conversion lives here and not in the models.
"""

from django import template

register = template.Library()

ENGLISH_DIGITS = "0123456789"
PERSIAN_DIGITS = "۰۱۲۳۴۵۶۷۸۹"

# Phase 2 deliberately rendered NO currency unit. The product decision has
# since changed (Phase 9-C): prices carry the Persian word «تومان» — appended
# here, the single presentation point shared by every price in the UI.
DIGIT_TRANSLATION = str.maketrans(ENGLISH_DIGITS, PERSIAN_DIGITS)


@register.filter
def persian_digits(value):
    """Convert ASCII digits in ``value`` to Persian digits."""
    if value is None:
        return ""
    return str(value).translate(DIGIT_TRANSLATION)


@register.filter
def money(value):
    """Format a price with thousands separators, Persian digits and «تومان».

    The currency unit is appended here so every rendered price — product
    cards, product detail, cart, checkout, orders — stays consistent without
    any template touching the unit itself. Presentation only: the underlying
    value is never modified.
    """
    if value is None or value == "":
        return ""
    return f"{persian_digits(f'{value:,}')} تومان"