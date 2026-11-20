"""
Development settings — used for local development only.

Extends the shared settings in config.settings.base
"""

from .base import *  # noqa: F401, F403
from .base import BASE_DIR, env

DEBUG = True

ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["*"])

# ---------------------------------------------------------------------------
# SMS provider — development prints the OTP into the console (no real SMS).
# Production must configure a real provider class; MockSMSService refuses
# to run outside DEBUG.
# ---------------------------------------------------------------------------
SMS_SERVICE_CLASS = "apps.accounts.services.sms.KavenegarSMSService"


# ---------------------------------------------------------------------------
# Database — SQLite by default, optional local PostgreSQL
# ---------------------------------------------------------------------------
DB_ENGINE = env("DB_ENGINE", default="sqlite").strip().lower()

if DB_ENGINE == "sqlite":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

elif DB_ENGINE == "postgresql":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("DB_NAME"),
            "USER": env("DB_USER"),
            "PASSWORD": env("DB_PASSWORD"),
            "HOST": env("DB_HOST", default="localhost"),
            "PORT": env("DB_PORT", default="5432"),
        }
    }

else:
    raise ValueError(
        f"Unsupported DB_ENGINE: {DB_ENGINE}. "
        "Use 'sqlite' or 'postgresql'."
    )


# ---------------------------------------------------------------------------
# Logging — console output for local development
# ---------------------------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "[{asctime}] {levelname} {name} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "apps.orders": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}
