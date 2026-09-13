"""Forms used by the phone/OTP authentication flow."""

from django import forms

from .utils import PHONE_REGEX, normalize_persian_digits


class PhoneRequestOTPForm(forms.Form):
    """Step 1 — collect a valid Iranian mobile number.

    Validation only; business logic (rate limits, code generation) lives
    in the service layer.
    """

    phone = forms.CharField(
        max_length=15,
        label="شماره موبایل",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "inputmode": "tel",
                "autocomplete": "tel",
                "placeholder": "مثلاً ۰۹۱۲۳۴۵۶۷۸۹",
                "maxlength": "11",
            }
        ),
    )

    def clean_phone(self):
        phone = normalize_persian_digits(self.cleaned_data["phone"]).strip()
        if not PHONE_REGEX.fullmatch(phone):
            raise forms.ValidationError("شماره موبایل وارد شده صحیح نیست.")
        return phone


class OTPVerificationForm(forms.Form):
    """Step 2 — collect the phone (hidden) and the 6-digit OTP code.

    ``phone`` is prefilled from the session and used only for display;
    verification always uses the session phone (see views.verify_view).
    """

    phone = forms.CharField(max_length=15, widget=forms.HiddenInput())

    code = forms.CharField(
        max_length=6,
        min_length=6,
        label="کد تأیید",
        widget=forms.TextInput(
            attrs={
                "class": "form-control text-center",
                "inputmode": "numeric",
                "autocomplete": "one-time-code",
                "placeholder": "••••••",
                "maxlength": "6",
            }
        ),
    )

    def clean_code(self):
        code = normalize_persian_digits(self.cleaned_data["code"]).strip()
        if not (code.isdigit() and len(code) == 6):
            raise forms.ValidationError("کد تأیید باید ۶ رقمی باشد.")
        return code