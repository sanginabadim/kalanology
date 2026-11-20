
"""ZarinPal payment service — local mock isolation layer.

All ZarinPal SDK communication passes through the single seam
``_zarinpal_api``. During test execution, an unmocked call raises
``RuntimeError`` so no real gateway request can ever leak through.
"""

from __future__ import annotations

import logging
import sys
import math
from functools import partial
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

logger = logging.getLogger(__name__)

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


def _get_zarinpal_endpoints() -> tuple[bool, str, str]:
    """Return consistent REST and Gateway endpoints for the selected environment."""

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

    api_base_url = (
        "https://sandbox.zarinpal.com"
        if sandbox
        else "https://payment.zarinpal.com"
    )
    gateway_base_url = f"{api_base_url}/pg/StartPay/"

    return sandbox, api_base_url, gateway_base_url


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

    sandbox, api_base_url, _ = _get_zarinpal_endpoints()

    config = Config(
        sandbox=sandbox,
        merchant_id=merchant_id,
        access_token=access_token,
    )

    client = ZarinPal(config)

    request_timeout = env.float(
        "ZARINPAL_REQUEST_TIMEOUT_SECONDS",
        default=15.0,
    )
    if not math.isfinite(request_timeout) or request_timeout <= 0:
        raise ConfigurationError(
            "invalid_request_timeout",
            "ZARINPAL_REQUEST_TIMEOUT_SECONDS must be a positive finite number.",
        )

    # Apply a bounded timeout to every REST request made by this SDK client.
    # No automatic retries are introduced.
    client.http_client.request = partial(
        client.http_client.request,
        timeout=request_timeout,
    )

    client.base_url = api_base_url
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

    # 2. Select the customer gateway URL from the shared environment config.
    _, _, gateway_base_url = _get_zarinpal_endpoints()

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
    # 4. Prepare a short description from the order snapshot.
    product_titles = list(
        locked_order.items.order_by("id")
        .values_list("product_title", flat=True)[:2]
    )
    description = f"پرداخت سفارش {locked_order.number}"
    if len(product_titles) == 1:
        description += f" - {product_titles[0]}"

    # 5. Perform the gateway Request outside the transaction.
    try:
        response = _zarinpal_api(
            "POST",
            "/pg/v4/payment/request.json",
            data={
                "amount": int(amount),
                "currency": "IRT",
                "description": description,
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

        logger.error(
            "ZarinPal payment request failed (exception_type=%s).",
            type(exc).__name__,
        )
        raise PaymentServiceError(
            "Payment request could not be confirmed. Please contact support."
        ) from exc



def _call_inquiry_network(authority: str) -> dict:
    """Read payment status from ZarinPal without verifying it."""
    return _zarinpal_api(
        "POST",
        "/pg/v4/payment/inquiry.json",
        data={"authority": authority},
    )


def _parse_inquiry_response(response: Any) -> tuple[str | None, dict]:
    """Accept only a well-formed response containing data.status."""
    if not isinstance(response, dict):
        return None, {}
    payload = response.get("data")
    if not isinstance(payload, dict):
        return None, {}
    status = payload.get("status")
    if not isinstance(status, str) or not status:
        return None, {}
    return status.strip().upper(), payload


def inquire_payment(order: Order, authority: str) -> VerifyResult:
    """Use read-only Inquiry and finalize only a gateway VERIFIED status."""
    if not authority or authority.startswith(LOCAL_MOCK_AUTHORITY_PREFIX):
        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            "This payment authority cannot be inquired through ZarinPal.",
        )

    try:
        attempt_initial = PaymentAttempt.objects.get(authority=authority)
    except PaymentAttempt.DoesNotExist:
        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            "Payment attempt not found.",
        )

    if attempt_initial.order_id != order.pk:
        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            "Payment authority does not belong to this order.",
            attempt=attempt_initial,
        )

    # Network I/O is outside the database transaction.
    try:
        response = _call_inquiry_network(authority)
    except Exception as exc:
        logger.error(
            "ZarinPal Inquiry failed (attempt_id=%s exception_type=%s).",
            attempt_initial.pk,
            type(exc).__name__,
        )
        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            "Payment status could not be confirmed. Please try again later or contact support.",
            attempt=attempt_initial,
        )

    gateway_status, payload = _parse_inquiry_response(response)
    if gateway_status == "PAID":
        logger.info(
            "ZarinPal Inquiry reports PAID; starting Verify (attempt_id=%s).",
            attempt_initial.pk,
        )
        return verify_payment(order, authority)

    if gateway_status != "VERIFIED":
        logger.warning(
            "ZarinPal Inquiry did not confirm payment (attempt_id=%s gateway_status=%s).",
            attempt_initial.pk,
            gateway_status or "malformed",
        )
        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            "The gateway has not confirmed a verified payment.",
            attempt=attempt_initial,
        )

    # Preserve the global lock order: Order first, then PaymentAttempt.
    with transaction.atomic():
        order_locked = Order.objects.select_for_update().get(
            pk=attempt_initial.order_id
        )
        attempt_locked = PaymentAttempt.objects.select_for_update().get(
            pk=attempt_initial.pk,
            order=order_locked,
            authority=authority,
        )

        if (
            attempt_locked.status == PaymentStatus.VERIFIED
            and order_locked.status == OrderStatus.PAID
        ):
            return VerifyResult(
                VerifyResult.ALREADY_VERIFIED,
                "This payment has already been verified.",
                attempt=attempt_locked,
            )

        if attempt_locked.status not in (
            PaymentStatus.STARTED,
            PaymentStatus.AMBIGUOUS,
        ):
            return VerifyResult(
                VerifyResult.REVIEW_REQUIRED,
                "Payment attempt is not in a state that can be finalized by Inquiry.",
                attempt=attempt_locked,
            )

        if order_locked.status != OrderStatus.PENDING_PAYMENT:
            return VerifyResult(
                VerifyResult.REVIEW_REQUIRED,
                "Order is not in a state that can be paid.",
                attempt=attempt_locked,
            )

        order_updated = Order.objects.filter(
            pk=order_locked.pk,
            version=order_locked.version,
            status=OrderStatus.PENDING_PAYMENT,
        ).update(
            status=OrderStatus.PAID,
            version=F("version") + 1,
        )

        attempt_updates = {
            "status": PaymentStatus.VERIFIED,
            "verified_at": timezone.now(),
        }
        ref_id = payload.get("ref_id")
        if isinstance(ref_id, (str, int)) and not isinstance(ref_id, bool):
            ref_id = str(ref_id).strip()
            if ref_id:
                attempt_updates["ref_id"] = ref_id

        attempt_updated = PaymentAttempt.objects.filter(
            pk=attempt_locked.pk,
            order=order_locked,
            authority=authority,
            status__in=(PaymentStatus.STARTED, PaymentStatus.AMBIGUOUS),
        ).update(**attempt_updates)

        if order_updated != 1 or attempt_updated != 1:
            transaction.set_rollback(True)
            return VerifyResult(
                VerifyResult.REVIEW_REQUIRED,
                "Payment finalization conflicted with another update; manual review is required.",
                attempt=attempt_locked,
            )

        attempt_locked.refresh_from_db()
        result = VerifyResult(
            VerifyResult.VERIFIED,
            "Payment successfully verified.",
            attempt=attempt_locked,
        )

    return result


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
    """Extract the Verify code only from a valid ZarinPal data payload.

    Malformed or incomplete responses are routed to the safe
    AMBIGUOUS/REVIEW_REQUIRED path.
    """

    if not isinstance(response, dict):
        return None, {}

    payload = response.get("data")
    if not isinstance(payload, dict):
        return None, {}

    code = payload.get("code")
    if type(code) is not int:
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
    Code 101: confirm already-finalized state or safely mark a pending
    VERIFYING attempt AMBIGUOUS for later inquiry reconciliation.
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
        logger.error(
            "ZarinPal Verify request failed (attempt_id=%s, error_type=%s).",
            attempt.pk,
            type(exc).__name__,
        )

        # Conditional VERIFYING -> AMBIGUOUS.
        updated = PaymentAttempt.objects.filter(
            pk=attempt.pk,
            status=PaymentStatus.VERIFYING,
        ).update(status=PaymentStatus.AMBIGUOUS)

        if updated != 1:
            attempt.refresh_from_db()

            if attempt.status == PaymentStatus.VERIFIED:
                order_fresh = Order.objects.get(pk=order_locked.pk)

                if order_fresh.status == OrderStatus.PAID:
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
                "Payment status could not be confirmed. Please contact support.",
                attempt=attempt,
            )

        attempt.status = PaymentStatus.AMBIGUOUS
        return VerifyResult(
            VerifyResult.REVIEW_REQUIRED,
            "Payment status could not be confirmed. Please contact support.",
            attempt=attempt,
        )

    # Parse response code defensively.
    code, payload = _parse_verify_response(response)

    if code == 100:
        ref_id = payload.get("ref_id")
        valid_ref_id = (
            (type(ref_id) is int and ref_id > 0)
            or (isinstance(ref_id, str) and bool(ref_id.strip()))
        )

        if not valid_ref_id:
            code = None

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
        # Lock Order first, then Attempt, matching the finalization lock order.
        with transaction.atomic():
            order_fresh = Order.objects.select_for_update().get(
                pk=order_locked.pk
            )
            attempt_fresh = PaymentAttempt.objects.select_for_update().get(
                pk=attempt.pk,
                order=order_fresh,
            )

            if (
                attempt_fresh.status == PaymentStatus.VERIFIED
                and order_fresh.status == OrderStatus.PAID
            ):
                return VerifyResult(
                    VerifyResult.ALREADY_VERIFIED,
                    "This payment has already been verified.",
                    attempt=attempt_fresh,
                )

            if (
                attempt_fresh.status == PaymentStatus.VERIFYING
                and order_fresh.status == OrderStatus.PENDING_PAYMENT
            ):
                updated = PaymentAttempt.objects.filter(
                    pk=attempt_fresh.pk,
                    order=order_fresh,
                    status=PaymentStatus.VERIFYING,
                ).update(status=PaymentStatus.AMBIGUOUS)

                if updated == 1:
                    attempt_fresh.status = PaymentStatus.AMBIGUOUS
                else:
                    attempt_fresh.refresh_from_db()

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
            order_fresh = Order.objects.get(pk=order_locked.pk)

            if order_fresh.status == OrderStatus.PAID:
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
