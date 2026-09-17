"""Views for phone/OTP authentication (session based).

Views stay thin: all business logic lives in ``services``.
"""

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.backends import ModelBackend
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.cart.services.merge import merge_session_cart_into_user
from apps.cart.services.session_cart import get_session_cart

from .forms import OTPVerificationForm, PhoneRequestOTPForm
from .services import otp as otp_service
from .utils import get_client_ip

SESSION_PHONE_KEY = "otp_phone"

MERGE_SKIPPED_MESSAGE = (
    "برخی از کالاهای سبد خرید قبلی شما دیگر در دسترس نیستند و نادیده گرفته شدند."
)


def login_view(request):
    """Page 1 — enter the phone number and request an OTP."""
    if request.user.is_authenticated:
        return redirect("core:home")

    form = PhoneRequestOTPForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        phone = form.cleaned_data["phone"]
        try:
            otp_service.request_otp(
                phone=phone,
                ip_address=get_client_ip(request),
                user_agent=request.META.get("HTTP_USER_AGENT", ""),
            )
        except otp_service.RateLimited as exc:
            form.add_error("phone", str(exc))
        else:
            request.session[SESSION_PHONE_KEY] = phone
            return redirect(reverse("accounts:verify"))

    return render(request, "accounts/login.html", {"form": form})


def verify_view(request):
    """Page 2 — confirm the OTP and authenticate the user.

    The phone being verified always comes from the session (never from the
    client), which prevents switching the phone mid-flow.
    """
    if request.user.is_authenticated:
        return redirect("core:home")

    phone = request.session.get(SESSION_PHONE_KEY)
    if phone is None:
        return redirect(reverse("accounts:login"))

    form = OTPVerificationForm(request.POST or None, initial={"phone": phone})
    if request.method == "POST" and form.is_valid():
        try:
            user = otp_service.verify_otp(
                phone=phone, code=form.cleaned_data["code"]
            )
        except otp_service.OTPError as exc:
            form.add_error("code", str(exc))
        else:
            user.backend = f"{ModelBackend.__module__}.{ModelBackend.__qualname__}"
            # The guest cart is snapshotted *before* login: ``login()`` flushes
            # the session when a different user was already authenticated.
            guest_cart = get_session_cart(request)
            auth_login(request, user)
            request.session.pop(SESSION_PHONE_KEY, None)
            report = merge_session_cart_into_user(request, user, guest_cart)
            if report.skipped:
                messages.warning(request, MERGE_SKIPPED_MESSAGE)
            return redirect("core:home")

    otp = otp_service.latest_otp(phone)
    return render(
        request,
        "accounts/verify_otp.html",
        {
            "form": form,
            "phone": phone,
            "otp_expires_at": otp.expires_at if otp else None,
        },
    )


@require_POST
def logout_view(request):
    """Destroy the session (POST only — CSRF protects against forced logouts)."""
    auth_logout(request)
    return redirect("core:home")