"""OTP issuance and verification — the business layer of authentication."""

import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone

from ..models import OTPVerification
from .rate_limit import ip_request_allowed, phone_request_allowed
from .sms import get_sms_service

OTP_LIFETIME = timedelta(minutes=2)
MAX_ATTEMPTS = 3
OTP_DIGITS = 6


class OTPError(Exception):
    """Base for OTP flow failures; ``message`` is user-facing."""


class RateLimited(OTPError):
    """Phone or IP exceeded its request budget."""


class InvalidCode(OTPError):
    """No matching OTP or the code itself is wrong."""


class ExpiredCode(OTPError):
    """The OTP is older than 2 minutes."""


class AlreadyUsedCode(OTPError):
    """The OTP was already consumed."""


class TooManyAttempts(OTPError):
    """The OTP has 3 failed attempts already."""


def generate_code():
    """Return a cryptographically secure random 6-digit code."""
    return f"{secrets.randbelow(10 ** OTP_DIGITS):0{OTP_DIGITS}d}"


def latest_otp(phone):
    """Return the most recently created OTP for ``phone`` (or None)."""
    return OTPVerification.objects.filter(phone=phone).order_by("-created_at").first()


def request_otp(phone, ip_address="", user_agent=""):
    """Create and send a new OTP for ``phone``.

    Raises:
        RateLimited: the phone or IP exceeded its request budget.
    """
    if not phone_request_allowed(phone):
        raise RateLimited(
            "برای این شماره حداکثر ۳ درخواست کد در ۱۰ دقیقه مجاز است."
        )
    if not ip_request_allowed(ip_address):
        raise RateLimited(
            "تعداد درخواست‌های شما از این نشانی زیاد است؛ کمی بعد دوباره تلاش کنید."
        )

    code = generate_code()
    otp = OTPVerification.objects.create(
        phone=phone,
        code_hash=make_password(code),
        expires_at=timezone.now() + OTP_LIFETIME,
        ip_address=ip_address or None,
        user_agent=(user_agent or "")[:255],
    )
    get_sms_service().send_otp(phone, code)
    return otp


def verify_otp(phone, code):
    """Verify ``code`` for ``phone``; on success return the matching User.

    Rules enforced here (the ONLY source of truth):
      - the latest OTP for the phone is authoritative (issuing a new OTP
        invalidates the previous one),
      - 2-minute lifetime,
      - one-time use,
      - maximum 3 attempts.

    Raises:
        OTPError subclasses for user-facing failures.
    """
    otp = latest_otp(phone)
    if otp is None:
        raise InvalidCode("کد تأیید نامعتبر است.")

    if otp.is_used:
        raise AlreadyUsedCode("این کد قبلاً استفاده شده است.")
    if timezone.now() >= otp.expires_at:
        raise ExpiredCode("کد تأیید منقضی شده است.")
    if otp.attempts >= MAX_ATTEMPTS:
        raise TooManyAttempts("تعداد تلاش‌های ناموفق بیشتر از حد مجاز است؛ کد جدید درخواست کن.")

    if not check_password(code, otp.code_hash):
        otp.attempts += 1
        otp.save(update_fields=["attempts"])
        raise InvalidCode("کد تأیید اشتباه است.")

    otp.is_used = True
    otp.save(update_fields=["is_used"])

    User = get_user_model()
    user, _created = User.objects.get_or_create(phone=phone)
    return user