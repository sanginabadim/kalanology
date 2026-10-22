"""
Production settings — foundation only.

PostgreSQL, Gunicorn, Nginx and Docker are intentionally NOT configured
in this phase. Only secure-by-default foundations are prepared.
"""

from .base import *  # noqa: F401, F403
from .base import env

DEBUG = False

ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])

# ---------------------------------------------------------------------------
# SMS provider — production sends real OTPs via Kavenegar Verify Lookup.
# The API key lives only in the KAVENEGAR_API_KEY environment variable;
# a missing key raises a clear ImproperlyConfigured on first use.
# ---------------------------------------------------------------------------
SMS_SERVICE_CLASS = "apps.accounts.services.sms.KavenegarSMSService"

# ---------------------------------------------------------------------------
# Security foundations (safe defaults for a future real deployment)
# ---------------------------------------------------------------------------
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=True)
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = env.int("DJANGO_SECURE_HSTS_SECONDS", default=3600)
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"