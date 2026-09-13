"""SMS abstraction.

The authentication flow depends only on ``get_sms_service()``; the concrete
provider is selected through the ``SMS_SERVICE_CLASS`` setting.

Phase 1 ships only the development (mock) provider. Real providers such as
Kavenegar will be added in later phases and will read their credentials
from environment variables.
"""

import logging
from abc import ABC, abstractmethod
from importlib import import_module

from django.conf import settings

logger = logging.getLogger("accounts.sms")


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
        logger.info("[MOCK SMS] کد تأیید %s برای %s", code, phone)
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