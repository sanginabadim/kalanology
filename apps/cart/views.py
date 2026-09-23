"""Cart views — thin HTTP layer; all rules live in ``services``.

Only ``cart_detail`` is readable with GET. Everything that changes state is
POST-only and therefore CSRF-protected, and every route redirects back to the
cart so the user always sees the result of their action.
"""

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from apps.catalog.models import Product
from apps.core.seo import NOINDEX_ROBOTS

from .forms import AddToCartForm, UpdateQuantityForm
from .services.cart import (
    CartError,
    add_product,
    cart_summary,
    clear_cart,
    get_cart_lines,
    remove_product,
    update_quantity,
)

PRODUCT_NOT_FOUND_MESSAGE = "محصول مورد نظر پیدا نشد."
ADDED_MESSAGE = "محصول به سبد خرید اضافه شد."
UPDATED_MESSAGE = "تعداد کالا به‌روزرسانی شد."
REMOVED_MESSAGE = "کالا از سبد خرید حذف شد."
CLEARED_MESSAGE = "سبد خرید خالی شد."


def _posted_product(request):
    """Return the product referenced by ``product_id`` in POST, or ``None``.

    Cart rows are always identified by *product* — never by a database id — so
    the guest (session) cart and the stored cart share one code path and there
    is no cart-item id a client could tamper with.
    """
    try:
        product_id = int(request.POST.get("product_id", ""))
    except (TypeError, ValueError):
        return None
    return Product.objects.filter(pk=product_id).first()


def _validation_message(form):
    """First Persian error message of ``form``."""
    for errors in form.errors.values():
        if errors:
            return errors[0]
    return "ورودی نامعتبر است."


def cart_detail(request):
    """Show the cart (read-only)."""
    lines = get_cart_lines(request)
    return render(
        request,
        "cart/detail.html",
        {
            "lines": lines,
            "summary": cart_summary(lines),
            # A cart is per-visitor and thin — keep it out of the index.
            "seo_robots": NOINDEX_ROBOTS,
        },
    )


@require_POST
def cart_add(request):
    """Add a product to the cart."""
    product = _posted_product(request)
    if product is None:
        messages.error(request, PRODUCT_NOT_FOUND_MESSAGE)
        return redirect("cart:detail")

    form = AddToCartForm(request.POST)
    if not form.is_valid():
        messages.error(request, _validation_message(form))
        return redirect("cart:detail")

    try:
        add_product(request, product, form.cleaned_data["quantity"])
    except CartError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, ADDED_MESSAGE)
    return redirect("cart:detail")


@require_POST
def cart_update(request):
    """Set the quantity of an item already in the cart."""
    product = _posted_product(request)
    if product is None:
        messages.error(request, PRODUCT_NOT_FOUND_MESSAGE)
        return redirect("cart:detail")

    form = UpdateQuantityForm(request.POST)
    if not form.is_valid():
        messages.error(request, _validation_message(form))
        return redirect("cart:detail")

    try:
        update_quantity(request, product, form.cleaned_data["quantity"])
    except CartError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, UPDATED_MESSAGE)
    return redirect("cart:detail")


@require_POST
def cart_remove(request):
    """Remove one product from the cart."""
    product = _posted_product(request)
    if product is None:
        messages.error(request, PRODUCT_NOT_FOUND_MESSAGE)
        return redirect("cart:detail")

    try:
        remove_product(request, product)
    except CartError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, REMOVED_MESSAGE)
    return redirect("cart:detail")


@require_POST
def cart_clear(request):
    """Empty the cart."""
    clear_cart(request)
    messages.success(request, CLEARED_MESSAGE)
    return redirect("cart:detail")