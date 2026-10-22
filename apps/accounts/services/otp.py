"""OTP issuance and verification — the business layer of authentication."""

import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone

from ..models import OTPVerification
from .rate_limit import ip_request_allowed, phone_request_allowed
from .sms import SMSAmbiguousError, SMSDeliveryError, get_sms_service

OTP_LIFETIME = timedelta(minutes=2)
OTP_RESEND_COOLDOWN = timedelta(seconds=60)
MAX_ATTEMPTS = 3
OTP_DIGITS = 6


class OTPError(Exception):
    """Base for OTP flow failures; ``message`` is user-facing."""


class RateLimited(OTPError):
    """Phone or IP exceeded its request budget."""


class SMSUnavailable(OTPError):
    """The SMS provider failed; no usable code was issued."""


class ResendTooSoon(OTPError):
    """A fresh OTP already exists; user must wait before requesting again."""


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

    Idempotent within the resend cooldown: if an unused, non-expired OTP
    exists for this phone and was created within the cooldown window, no
    new SMS is sent and ``ResendTooSoon`` is raised instead.

    Raises:
        RateLimited: the phone or IP exceeded its request budget.
        ResendTooSoon: a fresh OTP already exists; wait before retrying.
        SMSUnavailable: the SMS provider failed.

    Failure policy:
      - definitive failure (provider answered with an error): the fresh
        record is deleted so no unusable code lingers;
      - ambiguous failure (network error / timeout / unreadable
        response — the SMS may still have been sent): the record is kept
        (marked used so it can never authenticate) and NO automatic
        resend is triggered; the user decides whether to retry. The
        ``SMSAmbiguousError`` carries the record id for observability.
    """
    if not phone_request_allowed(phone):
        raise RateLimited(
            "برای این شماره حداکثر ۳ درخواست کد در ۱۰ دقیقه مجاز است."
        )
    if not ip_request_allowed(ip_address):
        raise RateLimited(
            "تعداد درخواست‌های شما از این نشانی زیاد است؛ کمی بعد دوباره تلاش کنید."
        )

    now = timezone.now()
    cooldown_cutoff = now - OTP_RESEND_COOLDOWN

    # Lock existing OTP rows for this phone to prevent race conditions
    # when two requests arrive simultaneously.
    with transaction.atomic():
        existing = (
            OTPVerification.objects.select_for_update()
            .filter(phone=phone)
            .order_by("-created_at")
            .first()
        )
        if (
            existing is not None
            and not existing.is_used
            and existing.created_at >= cooldown_cutoff
            and now < existing.expires_at
        ):
            remaining = int(
                (existing.created_at + OTP_RESEND_COOLDOWN - now).total_seconds()
            )
            raise ResendTooSoon(
                f"کد تأیید قبلاً ارسال شده است. لطفاً {remaining} ثانیه صبر کنید."
            )

        code = generate_code()
        # Issuing a new OTP invalidates every previous one for this phone:
        # the old records are flagged as used so they can never authenticate
        # again — not even if the fresh record is later removed (e.g. a
        # definitive SMS failure deletes it).
        previous_ids = list(
            OTPVerification.objects.filter(phone=phone, is_used=False).values_list(
                "id", flat=True
            )
        )
        OTPVerification.objects.filter(id__in=previous_ids).update(is_used=True)
        otp = OTPVerification.objects.create(
            phone=phone,
            code_hash=make_password(code),
            expires_at=now + OTP_LIFETIME,
            ip_address=ip_address or None,
            user_agent=(user_agent or "")[:255],
        )
    try:
        get_sms_service().send_otp(phone, code)
    except SMSDeliveryError as exc:
        fresh_id = otp.id
        otp.delete()
        # The new code was never delivered, so the previously issued code
        # (if still inside its lifetime) must stay usable — restore it.
        _restore_previous_otps(phone, previous_ids, fresh_id)
        raise SMSUnavailable(str(exc)) from exc
    except SMSAmbiguousError as exc:
        exc.otp_id = otp.id
        otp.is_used = True
        otp.save(update_fields=["is_used"])
        raise SMSUnavailable(str(exc)) from exc
    return otp


def _restore_previous_otps(phone, previous_ids, fresh_id):
    """Re-activate the OTPs that were invalidated by a failed new request.

    Only safe while no *other* OTP has been issued for this phone in the
    meantime — otherwise two usable codes would coexist. The check keeps
    the "at most one usable OTP per phone" invariant intact.
    """
    if not previous_ids:
        return
    newer_exists = (
        OTPVerification.objects.filter(phone=phone)
        .exclude(id__in=previous_ids)
        .filter(id__gt=fresh_id)
        .exists()
    )
    if newer_exists:
        return
    OTPVerification.objects.filter(id__in=previous_ids, is_used=True).update(
        is_used=False
    )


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