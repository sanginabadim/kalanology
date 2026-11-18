
"""ZarinPal payment service — local mock isolation layer.

All ZarinPal SDK communication passes through the single seam
``_zarinpal_api``. During test execution, an unmocked call raises
``RuntimeError`` so no real gateway request can ever leak through.
"""

from __future__ import annotations

import sys
from decimal import Decimal
from typing import Any

import environ
from django.conf import settings
from django.core.signing import BadSignature, SignatureExpired, dumps, loads
from django.db import transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string

from zarinpal import ZarinPal
from zarinpal_utils.Config import Config

from ..models import Order, OrderStatus, PaymentAttempt, PaymentStatus

SALT = "kalanology.orders.payment.token"
TOKEN_TTL_SECONDS = 900  # 15 minutes

KALANOLOGY_ENV_DEFAULT = "production"
LOCAL_MOCK_AUTHORITY_PREFIX = "LOCALMOCK_"

env = environ.Env()


class ConditionalUpdateError(Exception):
    """Raised when a conditional UPDATE affects zero rows (stale Version)."""


class PaymentServiceError(Exception):
    """Base class for payment service errors."""


class VerifyResult:
    """Outcome of :func:`verify_payment`."""

    VERIFIED = "verified"
    ALREADY_VERIFIED = "already_verified"
    REVIEW_REQUIRED = "review_required"
    FAILED = "failed"

    def __init__(self, code: str, message: str, attempt: PaymentAttempt | None = None):
        self.code = code
        self.message = message
        self.attempt = attempt


class ConfigurationError(Exception):
    """Raised when configuration is invalid or missing."""

    def __init__(self, code: str, message: str, attempt: PaymentAttempt | None = None):
        self.code = code
        self.message = message
        self.attempt = attempt


def _get_kalanology_env() -> str:
    """Read KALANOLOGY_ENV from environment; fall back to safe default.

    Returns
    -------
    str
        One of ``"production"``, ``"development"``, or ``"test"``.
    """
    return env.str("KALANOLOGY_ENV", default=KALANOLOGY_ENV_DEFAULT)


def _zarinpal_api(method: str, path: str, data: dict | None = None) -> dict:
    """Single controlled boundary for all ZarinPal SDK calls."""

    if env.bool("ZARINPAL_TEST_MODE", default=False):
        raise RuntimeError(
            "ZarinPal SDK called in test mode. "
            "Patch apps.orders.services.payment._zarinpal_api with a "
            "deterministic fake response, or set ZARINPAL_TEST_MODE=False "
            "to allow real SDK calls."
        )

    merchant_id = env.str("ZARINPAL_MERCHANT_ID", default="")
    access_token = env.str("ZARINPAL_ACCESS_TOKEN", default="")

    if not merchant_id:
        raise ConfigurationError(
            "merchant_id_missing",
            "ZARINPAL_MERCHANT_ID is not configured. "
            "Set it in your .env file to enable ZarinPal integration.",
        )

    environment = _get_kalanology_env()

    if environment == "production":
        sandbox = env.bool("ZARINPAL_SANDBOX", default=None)

        if sandbox is None:
            raise ConfigurationError(
                "sandbox_setting_missing",
                "Production requires explicit ZARINPAL_SANDBOX=False setting.",
            )

        if sandbox is not False:
            raise ConfigurationError(
                "sandbox_enabled_in_production",
                "Production ZARINPAL_SANDBOX must be False.",
            )

    elif environment in ("development", "test"):
        sandbox = env.bool("ZARINPAL_SANDBOX", default=None)

        if sandbox is None:
            raise ConfigurationError(
                "sandbox_setting_missing",
                "Development/test requires explicit ZARINPAL_SANDBOX setting.",
            )

    else:
        raise ConfigurationError(
            "invalid_environment",
            f"Unknown KALANOLOGY_ENV value: '{environment}'. "
            "Must be 'production', 'development', or 'test'.",
        )

    config = Config(
        sandbox=sandbox,
        merchant_id=merchant_id,
        access_token=access_token,
    )

    client = ZarinPal(config)
    return client.request(method, path, data)


def _validate_amount(amount: Decimal) -> None:
    """Reject None, zero, negative, or non-integral amounts."""

    if amount is None:
        raise PaymentServiceError("Invalid payment amount.")

    if amount <= 0:
        raise PaymentServiceError("Payment amount must be positive.")

    if amount != amount.to_integral_value():
        raise PaymentServiceError("Payment amount must be an integer.")


def _generate_authority() -> str:
    """Generate a random authority token for gateway requests and tests."""
    return get_random_string(32).lower()


def _generate_local_mock_authority() -> str:
    """Generate a recognizable authority that can never reach ZarinPal."""
    return f"{LOCAL_MOCK_AUTHORITY_PREFIX}{get_random_string(32).lower()}"


def is_local_mock_enabled() -> bool:
    """Return whether the isolated local mock flow is explicitly enabled."""
    return bool(settings.DEBUG and env.bool("ZARINPAL_LOCAL_MOCK", default=False))



def _start_local_mock_payment(order: Order, user) -> dict:
    """
    Create a local mock payment attempt without any gateway communication.

    This function requires DEBUG=True and ZARINPAL_LOCAL_MOCK=True.
    """

    if not is_local_mock_enabled():
        raise ConfigurationError(
            "local_mock_not_allowed",
            "Local mock payment requires DEBUG=True and ZARINPAL_LOCAL_MOCK=True.",
        )

    with transaction.atomic():
        locked_order = Order.objects.select_for_update().get(pk=order.pk)

        if locked_order.user_id != user.pk:
            raise PaymentServiceError("The order does not belong to this user.")

        if locked_order.status != OrderStatus.PENDING_PAYMENT:
            raise PaymentServiceError(
                "Order is not in pending payment state."
            )

        amount = locked_order.online_payable
        _validate_amount(amount)

        unresolved_exists = PaymentAttempt.objects.filter(
            order=locked_order,
            status__in=[
                PaymentStatus.STARTED,
                PaymentStatus.VERIFYING,
                PaymentStatus.AMBIGUOUS,
            ],
        ).exists()

        if unresolved_exists:
            raise PaymentServiceError(
                "An unresolved payment attempt already exists for this order."
            )

        authority = _generate_local_mock_authority()

        attempt = PaymentAttempt.objects.create(
            order=locked_order,
            user=user,
            amount=amount,
            currency="IRT",
            authority=authority,
            status=PaymentStatus.STARTED,
        )

    # This URL is an internal local page, never an external gateway.
    return {
        "authority": authority,
        "gateway_url": reverse(
            "orders:mock_payment",
            kwargs={"attempt_id": attempt.pk},
        ),
        "mock": True,
        "attempt_id": attempt.pk,
    }


def start_payment(order: Order, user) -> dict:
    """Start a payment for ``order`` by ``user``.

    Returns ``{"authority": str, "gateway_url": str}``.

    Steps:
    1. Read and validate callback URL configuration.
    2. Lock Order inside transaction.atomic().
    3. Check for unresolved PaymentAttempts.
    4. Create PaymentAttempt in STARTED state with authority=NULL.
    5. Commit the transaction before making the network request.
    6. Call ZarinPal Request outside the transaction.
    7. Assign authority via conditional UPDATE.
    8. On uncertain network failure, mark Attempt AMBIGUOUS.
    """

    # Explicit local mock mode.
    # It is independent from ZARINPAL_TEST_MODE, which protects tests.
    if env.bool("ZARINPAL_LOCAL_MOCK", default=False):
        return _start_local_mock_payment(order, user)

    # 1. Read callback URL before creating any PaymentAttempt.
    callback_url = env.str(
        "ZARINPAL_CALLBACK_URL",
        default="https://domain/orders/payment/callback/",
    )

    callback_placeholder = "https://domain/orders/payment/callback/"

    # In test mode, callback configuration is not required.
    # In normal operation, reject the placeholder configuration.
    if not env.bool("ZARINPAL_TEST_MODE", default=False):
        if not callback_url or callback_url == callback_placeholder:
            raise ConfigurationError(
                "callback_url_not_configured",
                "ZARINPAL_CALLBACK_URL is not configured. "
                "Set it to your public HTTPS callback URL ending in "
                "/payment/callback/.",
            )

    # 2. Select the customer gateway URL.
    if env.bool("ZARINPAL_SANDBOX", default=False):
        gateway_base_url = "https://sandbox.zarinpal.com/pg/StartPay/"
    else:
        gateway_base_url = "https://www.zarinpal.com/pg/StartPay/"

    # 3. Lock Order and create PaymentAttempt inside one transaction.
    with transaction.atomic():
        locked_order = Order.objects.select_for_update().get(pk=order.pk)

        if locked_order.status != OrderStatus.PENDING_PAYMENT:
            raise PaymentServiceError(
                "Order is not in pending payment state."
            )

        amount = locked_order.online_payable
        _validate_amount(amount)

        # Check for unresolved PaymentAttempts using fresh DB state.
        unresolved_exists = PaymentAttempt.objects.filter(
            order=locked_order,
            status__in=[
                PaymentStatus.STARTED,
                PaymentStatus.VERIFYING,
                PaymentStatus.AMBIGUOUS,
            ],
        ).exists()

        if unresolved_exists:
            raise PaymentServiceError(
                "An unresolved payment attempt already exists for this order."
            )

        attempt = PaymentAttempt.objects.create(
            order=locked_order,
            user=user,
            amount=amount,
            currency="IRT",
            status=PaymentStatus.STARTED,
        )

    # Transaction committed. Order lock has been released.
    # 4. Perform the gateway Request outside the transaction.
    try:
        response = _zarinpal_api(
            "POST",
            "/pg/v4/payment/request.json",
            data={
                "amount": int(amount),
                "callback_url": callback_url,
            },
        )

        # 5. Validate the response and extract Authority.
        if not isinstance(response, dict):
            raise PaymentServiceError(
                "Invalid gateway response format."
            )

        response_data = response.get("data")

        if not isinstance(response_data, dict):
            response_data = {}

        authority = (
            response.get("authority")
            or response_data.get("authority")
        )

        if not authority:
            # The request may have reached the gateway, but no authority
            # was returned. Do not automatically retry this attempt.
            PaymentAttempt.objects.filter(
                pk=attempt.pk,
                status=PaymentStatus.STARTED,
            ).update(status=PaymentStatus.AMBIGUOUS)

            raise PaymentServiceError(
                "Gateway response missing authority."
            )

        # 6. Assign authority exactly once via conditional UPDATE.
        updated = PaymentAttempt.objects.filter(
            pk=attempt.pk,
            status=PaymentStatus.STARTED,
            authority__isnull=True,
        ).update(authority=authority)

        if updated != 1:
            raise PaymentServiceError(
                "Authority was already assigned or attempt state changed."
            )

        return {
            "authority": authority,
            "gateway_url": f"{gateway_base_url}{authority}",
        }

    except PaymentServiceError:
        PaymentAttempt.objects.filter(
            pk=attempt.pk,
            status=PaymentStatus.STARTED,
        ).update(status=PaymentStatus.AMBIGUOUS)
        raise

    except Exception as exc:
        # Network timeout, ConnectionError, HTTP 5xx, invalid JSON,
        # or another uncertain outcome.
        # Never automatically retry an ambiguous payment request.
        PaymentAttempt.objects.filter(
            pk=attempt.pk,
            status=PaymentStatus.STARTED,
        ).update(status=PaymentStatus.AMBIGUOUS)

        raise PaymentServiceError(
            f"Error communicating with payment gateway: {exc}"
        ) from exc


def _call_verify_network(authority: str, amount: int) -> dict:
    """Call ZarinPal verification through the controlled boundary."""

    return _zarinpal_api(
        "POST",
        "/pg/v4/payment/verify.json",
        data={
            "authority": authority,
            "amount": amount,
        },
    )


def _parse_verify_response(response: dict) -> tuple:
    """Safely extract an integer ZarinPal verify code from a response.

    Returns ``(code, payload)``. Anything that is not a dict, that lacks an
    integer code, or that carries malformed ``data`` yields ``(None, {})``
    so callers route it through the safe AMBIGUOUS/REVIEW_REQUIRED path.
    """

    if not isinstance(response, dict):
        return None, {}

    payload = response.get("data")

    if not isinstance(payload, dict):
        payload = {}

    code = response.get("code")

    if not isinstance(code, int):
        code = payload.get("code")

    if not isinstance(code, int):
        return None, {}

    return code, payload


def _finalize_payment(
    order_locked: Order,
    attempt_locked: PaymentAttempt,
    payload: dict,
) -> VerifyResult | None:
    """Atomically finalize a payment attempt inside the caller's transaction.

    Performs the Order-first conditional updates (Version-increment + PAID,
    and Attempt VERIFYING -> VERIFIED) and returns a VERIFIED result.

    If either conditional update affects zero rows, performs a genuine
    transaction rollback and returns None.
    """

    order_updated = Order.objects.filter(
        pk=order_locked.pk,
        version=order_locked.version,
        status=OrderStatus.PENDING_PAYMENT,
    ).update(
        version=F("version") + 1,
        status=OrderStatus.PAID,
    )

    attempt_updated = PaymentAttempt.objects.filter(
        pk=attempt_locked.pk,
        status=PaymentStatus.VERIFYING,
    ).update(
        status=PaymentStatus.VERIFIED,
        ref_id=str(payload.get("ref_id") or ""),
        verified_at=timezone.now(),
    )

    if order_updated != 1 or attempt_updated != 1:
        transaction.set_rollback(True)
        return None

    attempt_locked.refresh_from_db()

    return VerifyResult(
        VerifyResult.VERIFIED,
        "Payment successfully verified.",
        attempt=attempt_locked,
    )


def complete_local_mock_payment(attempt_id: int, user) -> VerifyResult:
    """Atomically complete one explicitly enabled local mock payment.

    This function never calls the SDK or performs network I/O. The Order is
    always locked before its PaymentAttempt to preserve the project lock order.
    """
    if not is_local_mock_enabled():
        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            "Local mock payment is not enabled.",
        )

    try:
        attempt_initial = PaymentAttempt.objects.only("order_id").get(
            pk=attempt_id,
            user=user,
            authority__startswith=LOCAL_MOCK_AUTHORITY_PREFIX,
        )
    except PaymentAttempt.DoesNotExist:
        return VerifyResult(VerifyResult.REVIEW_REQUIRED, "Local payment attempt not found.")

    with transaction.atomic():
        order_locked = Order.objects.select_for_update().get(pk=attempt_initial.order_id)
        attempt_locked = PaymentAttempt.objects.select_for_update().get(
            pk=attempt_id, order=order_locked, user=user,
            authority__startswith=LOCAL_MOCK_AUTHORITY_PREFIX,
        )

        if attempt_locked.status == PaymentStatus.VERIFIED and order_locked.status == OrderStatus.PAID:
            return VerifyResult(
                VerifyResult.ALREADY_VERIFIED,
                "این پرداخت آزمایشی قبلاً با موفقیت ثبت شده است.",
                attempt=attempt_locked,
            )

        if order_locked.user_id != user.pk or order_locked.status != OrderStatus.PENDING_PAYMENT:
            return VerifyResult(VerifyResult.REVIEW_REQUIRED, "وضعیت سفارش اجازه تکمیل پرداخت را نمی‌دهد.", attempt_locked)

        if attempt_locked.status != PaymentStatus.STARTED:
            return VerifyResult(VerifyResult.REVIEW_REQUIRED, "وضعیت تلاش پرداخت قابل تکمیل نیست.", attempt_locked)

        updated = PaymentAttempt.objects.filter(
            pk=attempt_locked.pk, status=PaymentStatus.STARTED,
            authority__startswith=LOCAL_MOCK_AUTHORITY_PREFIX,
        ).update(status=PaymentStatus.VERIFYING)
        if updated != 1:
            transaction.set_rollback(True)
            return VerifyResult(VerifyResult.REVIEW_REQUIRED, "تغییر وضعیت پرداخت ناموفق بود.", attempt_locked)

        order_updated = Order.objects.filter(
            pk=order_locked.pk, version=order_locked.version,
            status=OrderStatus.PENDING_PAYMENT, user=user,
        ).update(status=OrderStatus.PAID, version=F("version") + 1)

        attempt_updated = PaymentAttempt.objects.filter(
            pk=attempt_locked.pk, status=PaymentStatus.VERIFYING,
        ).update(
            status=PaymentStatus.VERIFIED,
            ref_id=f"LOCAL-MOCK-{attempt_locked.pk}",
            verified_at=timezone.now(),
        )

        if order_updated != 1 or attempt_updated != 1:
            transaction.set_rollback(True)
            return VerifyResult(VerifyResult.REVIEW_REQUIRED, "ثبت نهایی پرداخت آزمایشی ناموفق بود.", attempt_locked)

        attempt_locked.refresh_from_db()
        return VerifyResult(
            VerifyResult.VERIFIED,
            "پرداخت آزمایشی با موفقیت ثبت شد.",
            attempt=attempt_locked,
        )


def verify_payment(order: Order, authority: str) -> VerifyResult:
    """Verify a payment for ``order`` with ``authority``.

    Claim-Then-Verify: only a successful conditional STARTED -> VERIFYING
    transition may initiate Verify. Duplicate calls do not re-initiate Verify.

    Code 100: atomic Attempt VERIFIED + Order PAID + Version increment.
    Code 101: fresh database read only, no local state update.
    Unknown network outcomes: AMBIGUOUS or REVIEW_REQUIRED, never FAILED.
    """

    if authority.startswith(LOCAL_MOCK_AUTHORITY_PREFIX):
        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            "Local mock authorities cannot be verified through ZarinPal.",
        )

    # Step 1: Initial, non-locking lookup by Authority.
    try:
        attempt_initial = PaymentAttempt.objects.get(authority=authority)

    except PaymentAttempt.DoesNotExist:
        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            "Payment attempt not found.",
            attempt=None,
        )

    # Step 2: Obtain order_id from that Attempt.
    order_id = attempt_initial.order_id

    # Step 3-4: Enter transaction.atomic(), lock Order first.
    with transaction.atomic():
        order_locked = Order.objects.select_for_update().get(pk=order_id)

        # Step 5: Re-fetch Attempt using pk, order, and authority.
        attempt = PaymentAttempt.objects.get(
            pk=attempt_initial.pk,
            order=order_locked,
            authority=authority,
        )

        # Step 6: Validate current state.
        if attempt.status != PaymentStatus.STARTED:
            return VerifyResult(
                VerifyResult.REVIEW_REQUIRED,
                f"Payment attempt status is {attempt.get_status_display()}.",
                attempt=attempt,
            )

        # Step 7: Conditional STARTED -> VERIFYING.
        updated = PaymentAttempt.objects.filter(
            pk=attempt.pk,
            order=order_locked,
            authority=authority,
            status=PaymentStatus.STARTED,
        ).update(status=PaymentStatus.VERIFYING)

        # Step 8: Require update count == 1.
        if updated != 1:
            return VerifyResult(
                VerifyResult.REVIEW_REQUIRED,
                "Cannot update payment attempt status.",
                attempt=attempt,
            )

    # Transaction committed; locks released before network call.

    # Step 9: Perform external Verify request outside the transaction.
    # Use the freshly fetched Attempt's immutable amount.
    try:
        response = _call_verify_network(
            authority,
            int(attempt.amount),
        )

    except Exception as exc:
        # Conditional VERIFYING -> AMBIGUOUS.
        updated = PaymentAttempt.objects.filter(
            pk=attempt.pk,
            status=PaymentStatus.VERIFYING,
        ).update(status=PaymentStatus.AMBIGUOUS)

        if updated != 1:
            attempt.refresh_from_db()

            if attempt.status == PaymentStatus.VERIFIED:
                return VerifyResult(
                    VerifyResult.ALREADY_VERIFIED,
                    "This payment has already been verified.",
                    attempt=attempt,
                )

            if attempt.status == PaymentStatus.FAILED:
                return VerifyResult(
                    VerifyResult.FAILED,
                    "Payment was rejected by the gateway.",
                    attempt=attempt,
                )

            return VerifyResult(
                VerifyResult.REVIEW_REQUIRED,
                f"Payment attempt was modified concurrently; status is "
                f"{attempt.get_status_display()} (authority: {attempt.authority}). "
                "Manual review required.",
                attempt=attempt,
            )

        attempt.status = PaymentStatus.AMBIGUOUS
        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            f"Error verifying payment: {exc}",
            attempt=attempt,
        )

    # Parse response code defensively.
    code, payload = _parse_verify_response(response)

    if code == 100:
        # Order-first finalization lock.
        with transaction.atomic():
            order_locked2 = Order.objects.select_for_update().get(
                pk=order_locked.pk
            )

            attempt_locked = PaymentAttempt.objects.select_for_update().get(
                pk=attempt.pk
            )

            # Validate expected state.
            if attempt_locked.status != PaymentStatus.VERIFYING:
                transaction.set_rollback(True)

                return VerifyResult(
                    VerifyResult.REVIEW_REQUIRED,
                    "Payment attempt status has changed.",
                    attempt=attempt_locked,
                )

            finalized = _finalize_payment(
                order_locked2,
                attempt_locked,
                payload,
            )

        # VERIFIED is returned only after the atomic block commits.
        if finalized is not None:
            return finalized

        # A conditional update failed and the transaction was rolled back.
        # Re-read fresh state before constructing the result.
        attempt.refresh_from_db()
        order.refresh_from_db()

        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            f"Cannot finalize payment status. Order status: {order.status}; "
            f"attempt status: {attempt.status}. Manual review required.",
            attempt=attempt,
        )

    if code == 101:
        # Code 101: fresh database read only. No local state update.
        attempt_fresh = PaymentAttempt.objects.get(pk=attempt.pk)
        order_fresh = Order.objects.get(pk=order_locked.pk)

        if (
            attempt_fresh.status == PaymentStatus.VERIFIED
            and order_fresh.status == OrderStatus.PAID
        ):
            return VerifyResult(
                VerifyResult.ALREADY_VERIFIED,
                "This payment has already been verified.",
                attempt=attempt_fresh,
            )

        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            "Payment status is unknown; manual review required.",
            attempt=attempt_fresh,
        )

    # Unknown, malformed, missing, incomplete, or non-final response code.
    # Never classify as FAILED. Conditional VERIFYING -> AMBIGUOUS.
    updated = PaymentAttempt.objects.filter(
        pk=attempt.pk,
        status=PaymentStatus.VERIFYING,
    ).update(status=PaymentStatus.AMBIGUOUS)

    if updated != 1:
        attempt.refresh_from_db()

        if attempt.status == PaymentStatus.VERIFIED:
            return VerifyResult(
                VerifyResult.ALREADY_VERIFIED,
                "This payment has already been verified.",
                attempt=attempt,
            )

        if attempt.status == PaymentStatus.FAILED:
            return VerifyResult(
                VerifyResult.FAILED,
                "Payment was rejected by the gateway.",
                attempt=attempt,
            )

        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            "Attempt state has changed; manual review required.",
            attempt=attempt,
        )

    attempt.status = PaymentStatus.AMBIGUOUS
    return VerifyResult(
        VerifyResult.REVIEW_REQUIRED,
        "Unknown gateway response code; manual review required.",
        attempt=attempt,
    )
