"""Checkout form — recipient details only (Phase 6).

No money field exists here on purpose: every amount is calculated on the
server, so nothing a client sends about prices can reach an order.

The phone rule is the project's existing ``PHONE_REGEX`` from
``apps.accounts.utils``, reused instead of inventing a second, subtly
different pattern.
"""

from django import forms

from apps.accounts.utils import PHONE_REGEX, normalize_persian_digits

POSTAL_CODE_MAX_LENGTH = 10

TEXT_WIDGET = {"class": "form-control"}


class CheckoutForm(forms.Form):
    """Validate the recipient details of an order."""

    def __init__(self, *args, shipping_options=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.shipping_options = shipping_options or []
        for opt in self.shipping_options:
            sid = opt["supplier_id"]
            choices = [("online", "پرداخت آنلاین")]
            if opt.get("is_cod"):
                choices.append(("cod", "پس‌کرایه"))
            field = forms.ChoiceField(
                choices=choices,
                initial="online",
                required=False,
                widget=forms.RadioSelect,
                label=f"روش ارسال — {opt['supplier_name']}",
            )
            field.empty_value = "online"
            self.fields[f"shipping_method_{sid}"] = field

    full_name = forms.CharField(
        max_length=150,
        label="نام گیرنده",
        widget=forms.TextInput(attrs={**TEXT_WIDGET, "autocomplete": "name"}),
    )
    phone = forms.CharField(
        max_length=15,
        label="شماره تماس",
        widget=forms.TextInput(
            attrs={
                **TEXT_WIDGET,
                "inputmode": "tel",
                "autocomplete": "tel",
                "placeholder": "۰۹۱۲۳۴۵۶۷۸۹",
            }
        ),
    )
    province = forms.CharField(
        max_length=100,
        label="استان",
        widget=forms.TextInput(attrs={**TEXT_WIDGET, "autocomplete": "address-level1"}),
    )
    city = forms.CharField(
        max_length=100,
        label="شهر",
        widget=forms.TextInput(attrs={**TEXT_WIDGET, "autocomplete": "address-level2"}),
    )
    address = forms.CharField(
        label="نشانی",
        widget=forms.Textarea(
            attrs={**TEXT_WIDGET, "rows": 3, "autocomplete": "street-address"}
        ),
    )
    postal_code = forms.CharField(
        max_length=POSTAL_CODE_MAX_LENGTH,
        required=False,
        label="کد پستی",
        widget=forms.TextInput(attrs={**TEXT_WIDGET, "inputmode": "numeric"}),
    )
    note = forms.CharField(
        required=False,
        label="توضیحات",
        widget=forms.Textarea(attrs={**TEXT_WIDGET, "rows": 2}),
    )

    def clean_phone(self):
        """Accept Persian/Arabic digits, then apply the shared phone rule."""
        phone = normalize_persian_digits(self.cleaned_data["phone"]).strip()
        if not PHONE_REGEX.fullmatch(phone):
            raise forms.ValidationError("شماره تماس وارد شده صحیح نیست.")
        return phone

    def clean_postal_code(self):
        code = normalize_persian_digits(self.cleaned_data["postal_code"]).strip()
        if code and not code.isdigit():
            raise forms.ValidationError("کد پستی باید فقط شامل رقم باشد.")
        return code