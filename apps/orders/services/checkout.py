"""Checkout — turn the current cart into an order (Phase 6).

The whole operation is one transaction:

    read + revalidate the cart  →  create the order  →  create its items
                                →  empty the cart

If any step fails, everything is rolled back: there is never a half-written
order and never a half-emptied cart. Re-posting the same form after a success
cannot create a second order, because the cart is already empty by then (no
separate idempotency key is used in this phase).

Revalidation is deliberately strict and reuses Phase 5/4 only:

* every line must still be purchasable (active product, effective supplier,
  effective price). If even one line is not, the whole checkout is refused and
  the user is sent back to the cart with the offending product names;
* prices are always read fresh from the Phase 4 services, so a price change
  between viewing and placing the order is honoured — and no price sent by the
  client is ever trusted.
"""

from decimal import Decimal

from django.db import transaction

from apps.cart.models import Cart
from apps.cart.services.cart import clear_cart, get_cart_lines

from ..models import Order, OrderItem, OrderStatus
from .numbering import build_order_number, placeholder_number

EMPTY_CART_MESSAGE = "سبد خرید شما خالی است."
UNAVAILABLE_MESSAGE = "این کالاها در حال حاضر قابل خرید نیستند: {titles}"
ORDER_NUMBER_ERROR = "شماره سفارش ساخته نشد؛ دوباره تلاش کنید."


class CheckoutError(Exception):
    """Checkout was refused; ``str(error)`` is a Persian message for the user."""


def _unavailable_titles(lines):
    return [line.product.title for line in lines if not line.is_available]


def _build_items(order, lines):
    """Return unsaved ``OrderItem`` rows carrying the full snapshot.

    Every value comes from the cart line, which was calculated from the Phase 4
    services a moment earlier in this very request: no pricing or supplier
    logic is duplicated here, and no extra query is spent re-reading rows that
    were just loaded.
    """
    items = []
    for line in lines:
        supplier_product = line.supplier_product
        supplier = supplier_product.supplier if supplier_product else None
        items.append(
            OrderItem(
                order=order,
                product=line.product,
                supplier=supplier,
                product_title=line.product.title,
                product_slug=line.product.slug,
                supplier_name=supplier.name if supplier else "",
                supplier_external_id=(
                    supplier_product.external_id if supplier_product else ""
                ),
                purchase_price=(
                    supplier_product.supplier_cost if supplier_product else None
                ),
                unit_price=line.unit_price,
                quantity=line.quantity,
                line_total=line.line_total,
            )
        )
    return items


def place_order(request, user, data):
    """Create an order for ``user`` from the current cart, then empty it.

    ``data`` is ``CheckoutForm.cleaned_data``: recipient details only — there is
    no money field the client could tamper with.
    """
    with transaction.atomic():
        # Serialize concurrent checkouts on the cart itself: the second request
        # blocks here until the first one commits, then sees an empty cart and
        # is refused — two orders for one cart are impossible. (``select_for_update``
        # is a no-op on SQLite but correct on PostgreSQL; the sequential
        # revalidation below is the safety net on every backend.)
        Cart.objects.select_for_update().filter(user=user).first()

        # Re-read the cart right here. This single call re-runs supplier
        # selection and pricing through Phase 4, so the amounts frozen below are
        # the current ones, and an unavailable line is caught before any write.
        lines = get_cart_lines(request)
        if not lines:
            raise CheckoutError(EMPTY_CART_MESSAGE)

        unavailable = _unavailable_titles(lines)
        if unavailable:
            raise CheckoutError(
                UNAVAILABLE_MESSAGE.format(titles="، ".join(unavailable))
            )

        total = sum((line.line_total for line in lines), Decimal("0"))

        order = Order.objects.create(
            number=placeholder_number(),
            user=user,
            status=OrderStatus.PENDING_PAYMENT,
            full_name=data["full_name"],
            phone=data["phone"],
            province=data["province"],
            city=data["city"],
            address=data["address"],
            postal_code=data.get("postal_code", ""),
            note=data.get("note", ""),
            items_total=total,
            total_price=total,
        )
        # The final number embeds the primary key, so it is written immediately
        # after the insert — still inside this transaction, before any reader
        # outside it could ever see the placeholder.
        order.number = build_order_number(order)
        order.save(update_fields=["number"])

        OrderItem.objects.bulk_create(_build_items(order, lines))

        clear_cart(request)

    return order