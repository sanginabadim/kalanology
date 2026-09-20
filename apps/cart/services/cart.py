"""Cart operations shared by the guest (session) and user (database) carts.

The cart never stores prices or suppliers. Every read resolves the *current*
effective supplier and price through the Phase 4 services, and every write
first checks that the product can actually be bought right now:

* the product must be active,
* an effective supplier must exist (active supplier + active row + available),
* an effective price must exist.

Which supplier wins is *not* decided here — that stays in
``apps.suppliers.services.selection``.
"""

from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Prefetch

from apps.catalog.models import Product, ProductImage
from apps.suppliers.models import SupplierProduct
from apps.suppliers.services.pricing import get_effective_price
from apps.suppliers.services.selection import get_effective_supplier_product

from ..models import (
    CART_MAX_DISTINCT_ITEMS,
    CART_MAX_QUANTITY,
    CART_MIN_QUANTITY,
    Cart,
    CartItem,
)
from .session_cart import (
    add_session_quantity,
    clear_session_cart,
    get_session_cart,
    remove_session_item,
    set_session_quantity,
)

PRODUCT_INACTIVE_REASON = "این محصول در حال حاضر در فروشگاه عرضه نمی‌شود."
NO_SUPPLIER_REASON = "این محصول در حال حاضر تأمین‌کننده فعالی ندارد."
NO_PRICE_REASON = "قیمت این محصول هنوز تعیین نشده است."
NOT_IN_CART_REASON = "این محصول در سبد خرید شما نیست."
QUANTITY_REASON = f"تعداد باید بین {CART_MIN_QUANTITY} و {CART_MAX_QUANTITY} باشد."
GUEST_LIMIT_REASON = (
    f"سبد خرید مهمان حداکثر {CART_MAX_DISTINCT_ITEMS} محصول متفاوت را پشتیبانی "
    "می‌کند؛ برای افزودن کالای جدید ابتدا یکی از کالاها را حذف کنید."
)


class CartError(Exception):
    """A cart operation was refused; ``str(error)`` is a Persian message."""


#: Sentinel for :func:`build_line`'s ``supplier_product`` argument: it separates
#: "the caller did not resolve the supplier — do it here" from "the caller
#: resolved it and there is none" (``None``). Only the sentinel triggers the
#: selection query, so a caller that prefetched the candidates pays nothing.
_UNRESOLVED = object()



@dataclass(frozen=True)
class CartLine:
    """One calculated cart row, ready for the template.

    ``supplier_product`` / ``unit_price`` / ``line_total`` are ``None`` for an
    unavailable row (no supplier, no price or an inactive product).
    """

    product: Product
    quantity: int
    supplier_product: SupplierProduct | None
    unit_price: Decimal | None
    line_total: Decimal | None
    is_available: bool
    reason: str


@dataclass(frozen=True)
class CartSummary:
    """Cart totals; unavailable rows count in the quantity, never in money."""

    total_quantity: int
    total_price: Decimal
    unavailable_count: int


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def _image_prefetch(lookup):
    """Prefetch active gallery images into ``product.active_images``.

    Keeps ``Product.display_image`` query-free inside cart templates.
    """
    return Prefetch(
        lookup,
        queryset=ProductImage.objects.filter(is_active=True).order_by(
            "sort_order", "id"
        ),
        to_attr="active_images",
    )


def build_line(product, quantity, *, supplier_product=_UNRESOLVED):
    """Calculate one cart row from the product's *current* state.

    ``supplier_product`` is an optional, keyword-only performance hook for
    read-only list pages: pass the already-selected supply row (or ``None`` when
    the caller knows there is none) to skip the selection query. Omitting it —
    the only thing every existing caller does — keeps the original behaviour
    exactly, including resolving the supplier here.
    """
    unit_price = None
    reason = ""

    if not product.is_active:
        supplier_product = None
        reason = PRODUCT_INACTIVE_REASON
    else:
        if supplier_product is _UNRESOLVED:
            supplier_product = get_effective_supplier_product(product)
        if supplier_product is None:
            reason = NO_SUPPLIER_REASON
        else:
            unit_price = get_effective_price(product, supplier_product)
            if unit_price is None:
                reason = NO_PRICE_REASON

    return CartLine(
        product=product,
        quantity=quantity,
        supplier_product=supplier_product,
        unit_price=unit_price,
        line_total=None if unit_price is None else unit_price * quantity,
        is_available=unit_price is not None,
        reason=reason,
    )


def get_cart_lines(request):
    """Return the calculated cart rows (guest: session, user: database)."""
    if request.user.is_authenticated:
        return _user_cart_lines(request.user)
    return _session_cart_lines(request)


def _session_cart_lines(request):
    """Rows of the guest cart; products deleted since are skipped."""
    cart = get_session_cart(request)
    if not cart:
        return []

    products = {
        product.pk: product
        for product in Product.objects.filter(pk__in=cart.keys()).prefetch_related(
            _image_prefetch("images")
        )
    }
    lines = []
    for product_id, quantity in cart.items():  # insertion order
        product = products.get(product_id)
        if product is None:
            continue
        lines.append(build_line(product, quantity))
    return lines


def _user_cart_lines(user):
    """Rows of the stored cart, loaded with one query plus one per row."""
    cart = get_user_cart(user)
    if cart is None:
        return []

    items = cart.items.select_related("product").prefetch_related(
        _image_prefetch("product__images")
    )
    return [build_line(item.product, item.quantity) for item in items]


def cart_summary(lines):
    """Total quantity, payable total and unavailable count of ``lines``."""
    total_quantity = 0
    total_price = Decimal("0")
    unavailable_count = 0

    for line in lines:
        total_quantity += line.quantity
        if line.is_available:
            total_price += line.line_total
        else:
            unavailable_count += 1

    return CartSummary(
        total_quantity=total_quantity,
        total_price=total_price,
        unavailable_count=unavailable_count,
    )


# ---------------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------------
def get_user_cart(user):
    """The stored cart of ``user``, or ``None`` when it does not exist yet."""
    return Cart.objects.filter(user=user).first()


def get_or_create_user_cart(user):
    """The stored cart of ``user``, created on first use."""
    cart, _created = Cart.objects.get_or_create(user=user)
    return cart


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
def _require_quantity(quantity):
    if not CART_MIN_QUANTITY <= quantity <= CART_MAX_QUANTITY:
        raise CartError(QUANTITY_REASON)


def _require_purchasable(product, quantity):
    """Raise :class:`CartError` unless the product can be bought right now."""
    line = build_line(product, quantity)
    if not line.is_available:
        raise CartError(line.reason)


def _require_in_cart(request, product):
    """Return the stored item, or ``None`` for a guest row already present.

    Raises :class:`CartError` when the product is not in the caller's cart at
    all — the check doubles as the ownership guard, because the cart is always
    resolved from the request itself and never from client input.
    """
    if request.user.is_authenticated:
        cart = get_user_cart(request.user)
        item = None if cart is None else cart.items.filter(product=product).first()
        if item is None:
            raise CartError(NOT_IN_CART_REASON)
        return item

    if product.pk not in get_session_cart(request):
        raise CartError(NOT_IN_CART_REASON)
    return None


def add_product(request, product, quantity):
    """Add ``quantity`` of ``product`` to the caller's cart.

    Additional amounts accumulate and stop at the maximum quantity. A guest
    cart also refuses a further *distinct* product once it is full.
    """
    _require_quantity(quantity)
    _require_purchasable(product, quantity)

    if request.user.is_authenticated:
        cart = get_or_create_user_cart(request.user)
        item = cart.items.filter(product=product).first()
        if item is None:
            CartItem.objects.create(
                cart=cart, product=product, quantity=min(quantity, CART_MAX_QUANTITY)
            )
        else:
            item.quantity = min(item.quantity + quantity, CART_MAX_QUANTITY)
            item.save(update_fields=["quantity", "updated_at"])
        return

    session_cart = get_session_cart(request)
    if product.pk not in session_cart and len(session_cart) >= CART_MAX_DISTINCT_ITEMS:
        raise CartError(GUEST_LIMIT_REASON)
    add_session_quantity(request, product.pk, quantity)


def update_quantity(request, product, quantity):
    """Set the absolute ``quantity`` of an item already in the cart."""
    _require_quantity(quantity)
    item = _require_in_cart(request, product)

    if item is None:
        set_session_quantity(request, product.pk, quantity)
    else:
        item.quantity = quantity
        item.save(update_fields=["quantity", "updated_at"])


def remove_product(request, product):
    """Remove ``product`` from the caller's cart."""
    item = _require_in_cart(request, product)

    if item is None:
        remove_session_item(request, product.pk)
    else:
        item.delete()


def clear_cart(request):
    """Empty the caller's cart (the stored cart row itself is kept)."""
    if request.user.is_authenticated:
        cart = get_user_cart(request.user)
        if cart is not None:
            cart.items.all().delete()
    else:
        clear_session_cart(request)