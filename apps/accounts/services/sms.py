"""SMS abstraction.

The authentication flow depends only on ``get_sms_service()``; the concrete
provider is selected through the ``SMS_SERVICE_CLASS`` setting.

Kavenegar (production) uses the official ``kavenegar/kavenegar-python`` SDK
(``KavenegarAPI`` + ``verify_lookup``) and reads its credentials from
environment-backed settings; see ``config/settings/base.py``. The development
(mock) provider only prints the OTP into the console.
"""

import logging
from abc import ABC, abstractmethod
from importlib import import_module

import kavenegar
from django.conf import settings

logger = logging.getLogger("accounts.sms")


class SMSError(Exception):
    """Base for SMS delivery failures (never user-facing directly)."""


class SMSDeliveryError(SMSError):
    """Definitive delivery failure — the SMS was NOT sent.

    Safe for the OTP layer to invalidate the freshly created record so no
    unusable code lingers (nor consumes the user's rate-limit budget
    silently), and for the view to ask the user to retry.
    """


class SMSAmbiguousError(SMSError):
    """Ambiguous failure (network error / timeout / unreadable response).

    The SMS *may* have been sent, so the OTP layer must NOT invalidate the
    record and must NOT trigger an automatic resend — the user decides
    whether to retry once connectivity is back.
    """

    def __init__(self, message, otp_id=None):
        super().__init__(message)
        self.otp_id = otp_id


class SMSService(ABC):
    """Interface every SMS provider must implement."""

    @abstractmethod
    def send_otp(self, phone, code):
        """Send the OTP code to ``phone``."""
        raise NotImplementedError


class MockSMSService(SMSService):
    """Development-only provider that prints the OTP into the console.

    It refuses to run outside DEBUG so the OTP can never leak into
    production logs.
    """

    def send_otp(self, phone, code):
        if not settings.DEBUG:
            raise RuntimeError(
                "MockSMSService must never be used outside development."
            )
        logger.info("[MOCK SMS] کد تأیید برای %s ارسال شد: %s", phone, code)
        return None


class KavenegarSMSService(SMSService):
    """Production provider — Kavenegar Verify Lookup (template ``otp-login``).

    Contract (official ``kavenegar/kavenegar-python`` SDK): POSTs form-encoded
    ``receptor`` / ``token`` / ``template`` / ``type`` to
    ``https://api.kavenegar.com/v1/{apikey}/verify/lookup.json`` via
    ``KavenegarAPI(api_key).verify_lookup(params)``.

    - ``receptor``: destination mobile number,
    - ``token``: the OTP code,
    - ``template``: approved template name (``otp-login``),
    - ``type``: ``sms``.

    SDK ``APIException`` (API-level failure → nothing sent) maps to
    ``SMSDeliveryError``. SDK ``HTTPException`` (network/timeout/unreadable
    response → delivery state unknown) maps to ``SMSAmbiguousError``. No
    automatic retry on timeout or ambiguous responses — the user decides
    whether to retry once connectivity is back.

    Credentials come only from settings backed by environment variables; the
    OTP code and the API key are never logged.
    """

    def _settings(self, name):
        value = getattr(settings, name, "")
        if not value:
            from django.core.exceptions import ImproperlyConfigured

            raise ImproperlyConfigured(f"{name} is not configured.")
        return value

    def send_otp(self, phone, code):
        api_key = self._settings("KAVENEGAR_API_KEY")
        template = self._settings("KAVENEGAR_TEMPLATE")

        api = kavenegar.KavenegarAPI(api_key)
        params = {
            "receptor": phone,
            "token": code,
            "template": template,
            "type": "sms",
        }
        try:
            api.verify_lookup(params)
        except kavenegar.APIException as exc:
            # Kavenegar answered with an API-level error: nothing was sent.
            logger.warning("Kavenegar API error")
            raise SMSDeliveryError(
                "ارسال پیامک ناموفق بود؛ کمی بعد دوباره تلاش کنید."
            ) from exc
        except kavenegar.HTTPException as exc:
            # Network failure or timeout: the SMS may still have been sent.
            logger.warning("Kavenegar request failed: %s", type(exc).__name__)
            raise SMSAmbiguousError(
                "ارسال پیامک با خطا مواجه شد؛ اتصال را بررسی و دوباره تلاش کنید."
            ) from exc
        logger.info("Kavenegar OTP sent to %s", phone)
        return None


def get_sms_service():
    """Instantiate the SMS provider configured in ``SMS_SERVICE_CLASS``.

    The class path lives in settings so development and production can use
    different providers without any change to the authentication logic.
    """
    class_path = getattr(settings, "SMS_SERVICE_CLASS", "")
    if not class_path:
        from django.core.exceptions import ImproperlyConfigured

        raise ImproperlyConfigured("SMS_SERVICE_CLASS is not configured.")
    module_name, _, class_name = class_path.rpartition(".")
    service_class = getattr(import_module(module_name), class_name)
    return service_class()