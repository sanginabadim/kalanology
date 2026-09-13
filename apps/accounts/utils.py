"""Small shared helpers for the accounts application."""

import re

# Iranian mobile numbers: 09 followed by exactly 9 digits.
PHONE_REGEX = re.compile(r"^09\d{9}$")

PERSIAN_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
ARABIC_DIGITS = "٠١٢٣٤٥٦٧٨٩"
ENGLISH_DIGITS = "0123456789"

_DIGIT_TRANSLATION = str.maketrans(
    PERSIAN_DIGITS + ARABIC_DIGITS,
    ENGLISH_DIGITS + ENGLISH_DIGITS,
)


def normalize_persian_digits(value):
    """Convert Persian/Arabic digits in ``value`` to English digits (0912...)."""
    return str(value).translate(_DIGIT_TRANSLATION)


def get_client_ip(request):
    """Return the best-effort client IP address from the request.

    Honors the X-Forwarded-For header (assumes the LEFTMOST value is the
    real client; adjust proxies later if a trusted proxy is introduced).
    """
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "")