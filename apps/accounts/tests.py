"""Tests — accounts application.

Phase 0: custom user model.
Phase 1: phone/OTP authentication (forms, services, views, security).
"""

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from .forms import OTPVerificationForm, PhoneRequestOTPForm
from .models import OTPVerification
from .services import otp as otp_service

User = get_user_model()

PHONE = "09123456789"


class FakeSMSService:
    def __init__(self):
        self.last_code = None

    def send_otp(self, phone, code):
        self.last_code = code


class OTPBase(TestCase):
    def setUp(self):
        self.sms_service = FakeSMSService()
        self.sms_patcher = mock.patch(
            "apps.accounts.services.otp.get_sms_service",
            return_value=self.sms_service,
        )
        self.sms_patcher.start()
        self.addCleanup(self.sms_patcher.stop)

    def request_otp(self, phone=PHONE, ip="127.0.0.1"):
        return otp_service.request_otp(phone=phone, ip_address=ip)


class CustomUserModelTest(TestCase):
    def test_username_field_is_phone(self):
        self.assertEqual(User.USERNAME_FIELD, "phone")

    def test_username_attribute_is_removed(self):
        field_names = [field.name for field in User._meta.get_fields()]
        self.assertNotIn("username", field_names)
        self.assertIsNone(User.username)

    def test_phone_field_is_unique(self):
        field = User._meta.get_field("phone")
        self.assertTrue(field.unique)

    def test_required_fields_is_empty(self):
        self.assertEqual(User.REQUIRED_FIELDS, [])

    def test_create_user_with_phone(self):
        user = User.objects.create_user(phone=PHONE)
        self.assertEqual(user.phone, PHONE)
        self.assertFalse(user.has_usable_password())

    def test_duplicate_phone_is_rejected(self):
        User.objects.create_user(phone=PHONE)
        with self.assertRaises(IntegrityError):
            User.objects.create_user(phone=PHONE)

    def test_timestamps_are_set_automatically(self):
        user = User.objects.create_user(phone=PHONE)
        self.assertIsNotNone(user.created_at)
        self.assertIsNotNone(user.updated_at)

    def test_str_returns_phone(self):
        user = User.objects.create_user(phone=PHONE)
        self.assertEqual(str(user), PHONE)


class PhoneRequestOTPFormTest(SimpleTestCase):
    def test_valid_phone(self):
        form = PhoneRequestOTPForm({"phone": PHONE})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["phone"], PHONE)

    def test_persian_digits_are_normalized(self):
        form = PhoneRequestOTPForm({"phone": "۰۹۱۲۳۴۵۶۷۸۹"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["phone"], PHONE)

    def test_invalid_phone_formats_are_rejected(self):
        invalid_values = [
            "9123456789",
            "+989123456789",
            "0912345678",
            "091234567890",
            "0912345678a",
            "",
            "02112345678",
        ]
        for value in invalid_values:
            form = PhoneRequestOTPForm({"phone": value})
            self.assertFalse(form.is_valid(), f"expected invalid: {value!r}")


class OTPVerificationFormTest(SimpleTestCase):
    def test_valid_code(self):
        form = OTPVerificationForm({"phone": PHONE, "code": "123456"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["code"], "123456")

    def test_persian_digits_are_normalized(self):
        form = OTPVerificationForm({"phone": PHONE, "code": "۱۲۳۴۵۶"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["code"], "123456")

    def test_invalid_codes_are_rejected(self):
        for code in ["12345", "1234567", "abcdef", "", "12 456"]:
            form = OTPVerificationForm({"phone": PHONE, "code": code})
            self.assertFalse(form.is_valid(), f"expected invalid: {code!r}")


class RequestOTPTest(OTPBase):
    def test_creates_otp_with_six_digit_code(self):
        self.request_otp()
        self.assertRegex(self.sms_service.last_code, r"^\d{6}$")

    def test_stores_only_hash_not_plaintext(self):
        otp = self.request_otp()
        otp.refresh_from_db()
        self.assertNotEqual(otp.code_hash, self.sms_service.last_code)
        self.assertTrue(otp.code_hash.startswith("pbkdf2_"))
        self.assertFalse(otp.is_used)
        self.assertEqual(otp.attempts, 0)

    def test_expiry_is_two_minutes_from_creation(self):
        otp = self.request_otp()
        self.assertAlmostEqual(
            otp.expires_at,
            otp.created_at + timedelta(minutes=2),
            delta=timedelta(seconds=5),
        )

    def test_captures_client_context(self):
        otp = otp_service.request_otp(
            phone=PHONE, ip_address="10.20.30.40", user_agent="TestAgent"
        )
        otp.refresh_from_db()
        self.assertEqual(otp.ip_address, "10.20.30.40")
        self.assertEqual(otp.user_agent, "TestAgent")

    def test_newer_otp_invalidates_previous_one(self):
        self.request_otp()
        first_code = self.sms_service.last_code
        self.request_otp()
        with self.assertRaises(otp_service.InvalidCode):
            otp_service.verify_otp(PHONE, first_code)


class VerifyOTPTest(OTPBase):
    def test_correct_code_accepted(self):
        self.request_otp()
        user = otp_service.verify_otp(PHONE, self.sms_service.last_code)
        self.assertEqual(user.phone, PHONE)

    def test_wrong_code_rejected(self):
        self.request_otp()
        with self.assertRaises(otp_service.InvalidCode):
            otp_service.verify_otp(PHONE, "000000")

    def test_verify_without_any_request_rejected(self):
        with self.assertRaises(otp_service.InvalidCode):
            otp_service.verify_otp(PHONE, "123456")

    def test_failed_attempt_increments_counter(self):
        otp = self.request_otp()
        try:
            otp_service.verify_otp(PHONE, "000000")
        except otp_service.InvalidCode:
            pass
        otp.refresh_from_db()
        self.assertEqual(otp.attempts, 1)

    def test_expired_otp_is_rejected(self):
        otp = self.request_otp()
        otp.expires_at = timezone.now() - timedelta(seconds=1)
        otp.save(update_fields=["expires_at"])
        with self.assertRaises(otp_service.ExpiredCode):
            otp_service.verify_otp(PHONE, self.sms_service.last_code)

    def test_used_otp_is_rejected(self):
        self.request_otp()
        otp_service.verify_otp(PHONE, self.sms_service.last_code)
        with self.assertRaises(otp_service.AlreadyUsedCode):
            otp_service.verify_otp(PHONE, self.sms_service.last_code)

    def test_three_failed_attempts_block_the_fourth(self):
        self.request_otp()
        for _ in range(3):
            with self.assertRaises(otp_service.InvalidCode):
                otp_service.verify_otp(PHONE, "111111")
        with self.assertRaises(otp_service.TooManyAttempts):
            otp_service.verify_otp(PHONE, self.sms_service.last_code)


class UserCreationTest(OTPBase):
    def test_new_phone_creates_user(self):
        self.request_otp()
        otp_service.verify_otp(PHONE, self.sms_service.last_code)
        self.assertTrue(User.objects.filter(phone=PHONE).exists())
        self.assertEqual(User.objects.count(), 1)

    def test_existing_user_is_not_duplicated(self):
        User.objects.create_user(phone=PHONE)
        self.request_otp()
        otp_service.verify_otp(PHONE, self.sms_service.last_code)
        self.assertEqual(User.objects.filter(phone=PHONE).count(), 1)


class PhoneRateLimitTest(OTPBase):
    def test_three_requests_allowed_then_fourth_blocked(self):
        for _ in range(3):
            self.request_otp(phone=PHONE)
        with self.assertRaises(otp_service.RateLimited):
            self.request_otp(phone=PHONE)

    def test_different_phone_is_not_blocked(self):
        for _ in range(3):
            self.request_otp(phone=PHONE)
        otp = self.request_otp(phone="09129999999")
        self.assertIsNotNone(otp)

    def test_window_reset_allows_new_request(self):
        for _ in range(3):
            self.request_otp(phone=PHONE)
        OTPVerification.objects.update(
            created_at=timezone.now() - timedelta(minutes=11)
        )
        otp = self.request_otp(phone=PHONE)
        self.assertIsNotNone(otp)


class IPRateLimitTest(OTPBase):
    def test_five_requests_allowed_then_sixth_blocked(self):
        for i in range(5):
            self.request_otp(phone=f"0912000000{i}", ip="10.20.30.40")
        with self.assertRaises(otp_service.RateLimited):
            self.request_otp(phone="09120000005", ip="10.20.30.40")

    def test_window_reset_allows_new_request(self):
        for i in range(5):
            self.request_otp(phone=f"0912000000{i}", ip="10.20.30.40")
        OTPVerification.objects.update(
            created_at=timezone.now() - timedelta(hours=2)
        )
        otp = self.request_otp(phone="09120000005", ip="10.20.30.40")
        self.assertIsNotNone(otp)


class LoginViewTest(OTPBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("accounts:login")

    def test_login_page_renders_with_csrf(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "دریافت کد ورود")
        self.assertContains(response, "csrfmiddlewaretoken")

    def test_valid_phone_redirects_to_verify_and_sends_otp(self):
        response = self.client.post(self.url, {"phone": PHONE})
        self.assertRedirects(response, reverse("accounts:verify"))
        self.assertEqual(self.client.session.get("otp_phone"), PHONE)
        self.assertIsNotNone(self.sms_service.last_code)

    def test_invalid_phone_shows_error(self):
        response = self.client.post(self.url, {"phone": "9123456789"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "شماره موبایل وارد شده صحیح نیست.")

    def test_authenticated_user_is_redirected_home(self):
        user = User.objects.create_user(phone=PHONE)
        self.client.force_login(user)
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("core:home"))

    def test_phone_rate_limit_message_is_shown(self):
        for _ in range(3):
            self.request_otp()
        response = self.client.post(self.url, {"phone": PHONE})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "حداکثر ۳ درخواست کد در ۱۰ دقیقه")


class VerifyViewTest(OTPBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("accounts:verify")
        session = self.client.session
        session["otp_phone"] = PHONE
        session.save()

    def test_verify_page_renders_with_phone_and_timer(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, PHONE)
        self.assertContains(response, "otp-timer")
        self.assertContains(response, "csrfmiddlewaretoken")

    def test_verify_without_session_phone_redirects_to_login(self):
        session = self.client.session
        del session["otp_phone"]
        session.save()
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("accounts:login"))

    def test_correct_code_logs_user_in(self):
        self.request_otp()
        response = self.client.post(
            self.url,
            {"phone": PHONE, "code": self.sms_service.last_code},
        )
        self.assertRedirects(response, reverse("core:home"))
        self.assertTrue(User.objects.filter(phone=PHONE).exists())
        self.assertIn("_auth_user_id", self.client.session)
        self.assertNotIn("otp_phone", self.client.session)

    def test_wrong_code_shows_error_and_increments_attempts(self):
        self.request_otp()
        response = self.client.post(self.url, {"phone": PHONE, "code": "000000"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "کد تأیید اشتباه است.")
        self.assertEqual(otp_service.latest_otp(PHONE).attempts, 1)

    def test_expired_code_shows_error(self):
        self.request_otp()
        OTPVerification.objects.update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        response = self.client.post(
            self.url,
            {"phone": PHONE, "code": self.sms_service.last_code},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "کد تأیید منقضی شده است.")

    def test_phone_comes_from_session_not_from_post(self):
        """The verified phone must come from the session, never client input."""
        self.request_otp(phone=PHONE)
        response = self.client.post(
            self.url,
            {"phone": "09127777777", "code": self.sms_service.last_code},
        )
        self.assertRedirects(response, reverse("core:home"))
        self.assertTrue(User.objects.filter(phone=PHONE).exists())
        self.assertFalse(User.objects.filter(phone="09127777777").exists())


class LogoutViewTest(TestCase):
    def test_authenticated_user_can_logout(self):
        user = User.objects.create_user(phone=PHONE)
        self.client.force_login(user)
        response = self.client.post(reverse("accounts:logout"))
        self.assertRedirects(response, reverse("core:home"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_logout_requires_post(self):
        response = self.client.get(reverse("accounts:logout"))
        self.assertEqual(response.status_code, 405)


class SecurityTest(OTPBase):
    """Cross-cutting security checks for the whole flow."""

    def setUp(self):
        super().setUp()
        self.verify_url = reverse("accounts:verify")
        session = self.client.session
        session["otp_phone"] = PHONE
        session.save()

    def test_csrf_protection_is_enforced(self):
        csrf_client = Client(enforce_csrf_checks=True)
        response = csrf_client.post(reverse("accounts:login"), {"phone": PHONE})
        self.assertEqual(response.status_code, 403)

    def test_used_otp_cannot_authenticate_via_view(self):
        self.request_otp()
        code = self.sms_service.last_code
        self.client.post(self.verify_url, {"phone": PHONE, "code": code})
        self.client.post(reverse("accounts:logout"))

        # After logout the server sent a deletion cookie (empty value); the
        # test client keeps it, so a freshly saved session would never reach
        # the client. Clear cookies so the client gets a brand-new session.
        self.client.cookies.clear()
        session = self.client.session
        session["otp_phone"] = PHONE
        session.save()

        response = self.client.post(
            self.verify_url, {"phone": PHONE, "code": code}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "این کد قبلاً استفاده شده است.")

    def test_expired_otp_cannot_authenticate_via_view(self):
        self.request_otp()
        OTPVerification.objects.update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        response = self.client.post(
            self.verify_url,
            {"phone": PHONE, "code": self.sms_service.last_code},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "کد تأیید منقضی شده است.")
        self.assertNotIn("_auth_user_id", self.client.session)


class GuestCheckoutRedirectTest(OTPBase):
    """D20 — Guest Cart → Login/OTP → Merge → Checkout (safe ``next``).

    Only ``/checkout/`` is honoured as a post-login destination; everything
    else falls back to the home page so no open redirect is possible.
    """

    def setUp(self):
        super().setUp()
        self.login_url = reverse("accounts:login")
        self.verify_url = reverse("accounts:verify")
        self.home_url = reverse("core:home")
        self.checkout_url = reverse("orders:checkout")

    def _set_session_phone(self):
        session = self.client.session
        session["otp_phone"] = PHONE
        session.save()

    def test_login_keeps_next_to_verify(self):
        response = self.client.post(
            f"{self.login_url}?next={self.checkout_url}", {"phone": PHONE}
        )
        self.assertRedirects(
            response, f"{self.verify_url}?next={self.checkout_url}"
        )

    def test_login_without_next_still_goes_to_verify(self):
        response = self.client.post(self.login_url, {"phone": PHONE})
        self.assertRedirects(response, self.verify_url)

    def test_login_ignores_external_next(self):
        response = self.client.post(
            f"{self.login_url}?next=https://malicious-site.com",
            {"phone": PHONE},
        )
        self.assertRedirects(response, self.verify_url)

    def test_verify_with_next_redirects_to_checkout(self):
        self.request_otp()
        self._set_session_phone()
        response = self.client.post(
            f"{self.verify_url}?next={self.checkout_url}",
            {"phone": PHONE, "code": self.sms_service.last_code},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], self.checkout_url)

    def test_verify_without_next_redirects_home(self):
        self.request_otp()
        self._set_session_phone()
        response = self.client.post(
            self.verify_url,
            {"phone": PHONE, "code": self.sms_service.last_code},
        )
        self.assertRedirects(response, self.home_url)

    def test_verify_ignores_external_next(self):
        self.request_otp()
        self._set_session_phone()
        response = self.client.post(
            f"{self.verify_url}?next=https://malicious-site.com",
            {"phone": PHONE, "code": self.sms_service.last_code},
        )
        self.assertRedirects(response, self.home_url)

    def test_verify_preserves_next_when_otp_is_wrong(self):
        self.request_otp()
        self._set_session_phone()
        response = self.client.post(
            f"{self.verify_url}?next={self.checkout_url}",
            {"phone": PHONE, "code": "000000"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertContains(response, 'name="next"')

    def test_next_survives_the_round_trip_as_post(self):
        response = self.client.post(
            f"{self.login_url}?next={self.checkout_url}", {"phone": PHONE}
        )
        verify_target = response["Location"]
        get_response = self.client.get(verify_target)
        self.assertContains(get_response, 'name="next"')
        self.request_otp()
        post_response = self.client.post(
            verify_target,
            {
                "phone": PHONE,
                "code": self.sms_service.last_code,
                "next": self.checkout_url,
            },
        )
        # ``assertRedirects`` would follow ``/checkout/`` into the checkout
        # view, which itself redirects (empty cart in this redirect-only test).
        # The 302 target is the real assertion here.
        self.assertEqual(post_response.status_code, 302)
        self.assertEqual(post_response["Location"], self.checkout_url)

    def test_authenticated_user_with_next_goes_to_checkout(self):
        user = User.objects.create_user(phone=PHONE)
        self.client.force_login(user)
        response = self.client.get(f"{self.login_url}?next={self.checkout_url}")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], self.checkout_url)