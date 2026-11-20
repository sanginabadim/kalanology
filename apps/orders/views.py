"""Checkout and order views — thin HTTP layer; all rules live in ``services``.

Only ``checkout`` accepts POST (placing an order, CSRF-protected); the order
pages are read-only. Orders are always looked up by ``number`` **and** by the
requesting user, so no client-supplied id can reach somebody else's document.
"""

import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Prefetch
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from apps.cart.services.cart import cart_summary, get_cart_lines
from apps.core.seo import NOINDEX_ROBOTS

from .models import Order, OrderItem, PaymentAttempt, PaymentStatus
from .services.payment import (
    ConfigurationError,
    LOCAL_MOCK_AUTHORITY_PREFIX,
    PaymentServiceError,
    VerifyResult,
    complete_local_mock_payment,
    is_local_mock_enabled,
    start_payment,
    inquire_payment,
)
from .services.pricing import calculate_shipping_allocations, resolve_shipping_cost

from .forms import CheckoutForm
from .services.checkout import CheckoutError, EMPTY_CART_MESSAGE, place_order

#: Same page size as the catalog.
logger = logging.getLogger(__name__)

ORDERS_PAGE_SIZE = 12

NOT_CHECKOUTABLE_MESSAGE = (
    "برخی از کالاهای سبد خرید شما در حال حاضر قابل خرید نیستند؛ "
    "ابتدا آن‌ها را از سبد حذف کنید."
)
ORDER_PLACED_MESSAGE = "سفارش شما با شماره {number} ثبت شد."


def _recipient_initial(user):
    """Prefill the form from the user's last order (UX only).

    The values are still validated like any other input; nothing here is
    trusted more than what the user types.
    """
    last_order = (
        Order.objects.filter(user=user)
        .only("full_name", "phone", "province", "city", "address", "postal_code")
        .first()
    )
    if last_order is None:
        return {"phone": user.phone}
    return {
        "full_name": last_order.full_name,
        "phone": last_order.phone or user.phone,
        "province": last_order.province,
        "city": last_order.city,
        "address": last_order.address,
        "postal_code": last_order.postal_code,
    }


@login_required
def checkout(request):
    """Show the checkout form and place the order on POST."""
    lines = get_cart_lines(request)
    summary = cart_summary(lines)
    if not summary.total_quantity:
        messages.warning(request, EMPTY_CART_MESSAGE)
        return redirect("cart:detail")
    if summary.unavailable_count:
        unavailable_titles = [
            line.product.title
            for line in lines
            if not line.is_available and getattr(line, "product", None) is not None
        ]
        if unavailable_titles:
            messages.error(
                request,
                f"{NOT_CHECKOUTABLE_MESSAGE} ({'، '.join(unavailable_titles)})",
            )
        else:
            messages.error(request, NOT_CHECKOUTABLE_MESSAGE)
        return redirect("cart:detail")

    # --- shipping options (Phase 6) ---
    alloc_lines = []
    for line in lines:
        sp = line.supplier_product
        supplier = sp.supplier if sp else None
        alloc_lines.append({
            "supplier_id": supplier.pk if supplier else None,
            "supplier": supplier,
            "supplier_product": sp,
            "quantity": line.quantity,
            "is_free_shipping": False,
        })

    try:
        allocations = calculate_shipping_allocations(alloc_lines)
    except Exception:
        allocations = []

    # Build shipping options per supplier for the template.
    shipping_options = []
    by_supplier = {}
    for line in lines:
        sp = line.supplier_product
        supplier = sp.supplier if sp else None
        sid = supplier.pk if supplier else None
        by_supplier.setdefault(sid, []).append(line)

    for alloc in allocations:
        sid = alloc["supplier_id"]
        supplier = None
        for line in lines:
            sp = line.supplier_product
            s = sp.supplier if sp else None
            if s is not None and s.pk == sid:
                supplier = s
                break
        if supplier is None:
            continue
        cost = alloc["shipping_cost"]
        if cost is None:
            messages.error(request, "هزینهٔ ارسال برای برخی کالاها تعریف نشده است.")
            return redirect("cart:detail")
        shipping_options.append({
            "supplier_id": sid,
            "supplier_name": supplier.name,
            "shipping_cost": cost,
            "is_cod": supplier.shipping_is_cod,
        })

    # Deduplicate by supplier_id
    seen = set()
    unique_options = []
    for opt in shipping_options:
        if opt["supplier_id"] not in seen:
            seen.add(opt["supplier_id"])
            unique_options.append(opt)
    shipping_options = unique_options

    if request.method == "POST":
        form = CheckoutForm(request.POST, shipping_options=shipping_options)
        if form.is_valid():
            try:
                order = place_order(request, request.user, form.cleaned_data)
            except CheckoutError as exc:
                messages.error(request, str(exc))
                return redirect("cart:detail")

            messages.success(
                request, ORDER_PLACED_MESSAGE.format(number=order.number)
            )
            return redirect("orders:detail", number=order.number)
        # An invalid form falls through and is re-rendered with its errors.
    else:
        form = CheckoutForm(initial=_recipient_initial(request.user), shipping_options=shipping_options)

    return render(
        request,
        "orders/checkout.html",
        {
            "form": form,
            "lines": lines,
            "summary": summary,
            "shipping_options": shipping_options,
            # Private, per-user and thin — never indexed.
            "seo_robots": NOINDEX_ROBOTS,
        },
    )


@login_required
def order_list(request):
    """List the requesting user's own orders, newest first."""
    orders = Order.objects.filter(user=request.user)
    page_obj = Paginator(orders, ORDERS_PAGE_SIZE).get_page(request.GET.get("page"))
    return render(
        request,
        "orders/order_list.html",
        {"page_obj": page_obj, "seo_robots": NOINDEX_ROBOTS},
    )


@login_required
def order_detail(request, number):
    """Show one order, but only when it belongs to the requesting user."""
    order = get_object_or_404(
        Order.objects.select_related("user").prefetch_related(
            # ``select_related`` inside the prefetch keeps the "view product"
            # links query-free (no N+1 over order lines).
            Prefetch("items", queryset=OrderItem.objects.select_related("product"))
        ),
        number=number,
        user=request.user,
    )
    return render(
        request,
        "orders/order_detail.html",
        {"order": order, "seo_robots": NOINDEX_ROBOTS},
    )


@require_POST
@login_required
def payment_start(request, order_id: int):
    """Start a ZarinPal payment for an order.

    Looks the order up by primary key (admin-facing, staff-only in practice)
    and delegates to ``start_payment``.
    """
    order = get_object_or_404(Order, pk=order_id, user=request.user)

    try:
        result = start_payment(order, request.user)
    except (PaymentServiceError, ConfigurationError) as exc:
        messages.error(request, str(exc))
        return redirect("orders:detail", number=order.number)

    if result.get("mock"):
        messages.info(request, "حالت پرداخت آزمایشی محلی فعال است؛ هیچ تراکنش واقعی انجام نمی‌شود.")
    else:
        messages.success(request, "به درگاه پرداخت منتقل شدید.")
    return redirect(result["gateway_url"])

def payment_callback(request):
    """ZarinPal callback URL with safe diagnostic logging.

    Session-independent: checks the payment status through Inquiry using the
    query string. Sensitive gateway values are never written to logs.
    """
    status = request.GET.get("Status")
    authority = request.GET.get("Authority")

    logger.info(
        "Payment callback received: method=%s status=%s authority_present=%s",
        request.method,
        status or "missing",
        bool(authority),
    )

    if not authority:
        logger.warning("Payment callback rejected: authority missing.")
        messages.error(request, "پرداخت توسط کاربر لغو شد یا داده ناقص است.")
        return redirect("orders:order_list")

    try:
        attempt = PaymentAttempt.objects.get(authority=authority)
    except PaymentAttempt.DoesNotExist:
        logger.warning("Payment callback rejected: matching attempt not found.")
        messages.error(request, "دفعهٔ پرداخت یافت نشد.")
        return redirect("orders:order_list")

    order = attempt.order

    if authority.startswith(LOCAL_MOCK_AUTHORITY_PREFIX):
        logger.warning(
            "Payment callback rejected: local mock attempt_id=%s.",
            attempt.pk,
        )
        messages.error(request, "پرداخت آزمایشی محلی از مسیر بازگشت زرین‌پال قابل تأیید نیست.")
        return redirect("orders:detail", number=order.number)

    if status == "NOK":
        logger.info(
            "Payment callback NOK received; local attempt state unchanged: attempt_id=%s.",
            attempt.pk,
        )
        messages.error(request, "پرداخت توسط کاربر لغو شد یا داده ناقص است.")
        return redirect("orders:order_list")

    if status != "OK":
        logger.warning(
            "Payment callback rejected: unexpected status attempt_id=%s status=%s.",
            attempt.pk,
            status or "missing",
        )
        messages.error(request, "پرداخت توسط کاربر لغو شد یا داده ناقص است.")
        return redirect("orders:order_list")

    logger.info("Payment inquiry starting: attempt_id=%s.", attempt.pk)

    try:
        result = inquire_payment(order, authority)
    except Exception:
        logger.exception(
            "Unexpected exception during payment inquiry: attempt_id=%s.",
            attempt.pk,
        )
        raise

    logger.info(
        "Payment inquiry finished: attempt_id=%s result_code=%s.",
        attempt.pk,
        result.code,
    )

    if result.code == VerifyResult.VERIFIED:
        messages.success(request, result.message)
        return redirect("orders:detail", number=order.number)

    if result.code == VerifyResult.ALREADY_VERIFIED:
        messages.info(request, result.message)
        return redirect("orders:detail", number=order.number)

    messages.error(request, result.message)
    return redirect("orders:detail", number=order.number)
@require_http_methods(["GET", "POST"])
@login_required
def mock_payment(request, attempt_id: int):
    """Display and confirm a local-only mock payment attempt."""
    if not is_local_mock_enabled():
        return HttpResponseBadRequest("Local mock payment is disabled.")

    attempt = get_object_or_404(
        PaymentAttempt.objects.select_related("order"),
        pk=attempt_id,
        user=request.user,
        order__user=request.user,
        authority__startswith=LOCAL_MOCK_AUTHORITY_PREFIX,
    )

    if request.method == "POST":
        result = complete_local_mock_payment(attempt.pk, request.user)
        if result.code in (VerifyResult.VERIFIED, VerifyResult.ALREADY_VERIFIED):
            messages.success(request, result.message)
        else:
            messages.error(request, result.message)
        return redirect("orders:detail", number=attempt.order.number)

    return render(
        request,
        "orders/mock_payment.html",
        {"attempt": attempt, "order": attempt.order, "seo_robots": NOINDEX_ROBOTS},
    )
