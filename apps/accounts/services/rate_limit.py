"""Rate limiting for OTP requests — database backed (MVP).

Kept in its own module so the storage backend can later be swapped for
Redis without changing views or the OTP service layer.
"""

from datetime import timedelta

from django.utils import timezone

from ..models import OTPVerification

PHONE_MAX_REQUESTS = 3
PHONE_WINDOW = timedelta(minutes=10)

IP_MAX_REQUESTS = 5
IP_WINDOW = timedelta(hours=1)


def phone_request_allowed(phone):
    """Whether ``phone`` may request another OTP (max 3 per 10 minutes)."""
    cutoff = timezone.now() - PHONE_WINDOW
    recent = OTPVerification.objects.filter(
        phone=phone, created_at__gte=cutoff
    ).count()
    return recent < PHONE_MAX_REQUESTS


def ip_request_allowed(ip_address):
    """Whether ``ip_address`` may request another OTP (max 5 per hour)."""
    if not ip_address:
        return True
    cutoff = timezone.now() - IP_WINDOW
    recent = OTPVerification.objects.filter(
        ip_address=ip_address, created_at__gte=cutoff
    ).count()
    return recent < IP_MAX_REQUESTS