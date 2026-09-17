"""Forms for the cart app — quantity validation only.

No form ever carries a price: prices are always calculated server-side, so
anything a client sends about money is ignored by design.
"""

from django import forms

from .models import CART_MAX_QUANTITY, CART_MIN_QUANTITY

QUANTITY_ERROR_MESSAGES = {
    "required": "تعداد را وارد کنید.",
    "invalid": "تعداد وارد شده معتبر نیست.",
    "min_value": f"تعداد باید حداقل {CART_MIN_QUANTITY} باشد.",
    "max_value": f"تعداد باید حداکثر {CART_MAX_QUANTITY} باشد.",
}


def quantity_widget():
    """Number input bound to the 1..99 limits (numeric keyboard on mobile)."""
    return forms.NumberInput(
        attrs={
            "class": "form-control",
            "min": CART_MIN_QUANTITY,
            "max": CART_MAX_QUANTITY,
            "step": 1,
            "inputmode": "numeric",
        }
    )


class AddToCartForm(forms.Form):
    """Validate an "add to cart" POST."""

    product_id = forms.IntegerField(widget=forms.HiddenInput())
    quantity = forms.IntegerField(
        label="تعداد",
        min_value=CART_MIN_QUANTITY,
        max_value=CART_MAX_QUANTITY,
        initial=CART_MIN_QUANTITY,
        error_messages=QUANTITY_ERROR_MESSAGES,
        widget=quantity_widget(),
    )


class UpdateQuantityForm(forms.Form):
    """Validate a "set quantity" POST (the product comes from the URL data)."""

    quantity = forms.IntegerField(
        label="تعداد",
        min_value=CART_MIN_QUANTITY,
        max_value=CART_MAX_QUANTITY,
        error_messages=QUANTITY_ERROR_MESSAGES,
        widget=quantity_widget(),
    )