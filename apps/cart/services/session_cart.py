"""Guest cart stored in the session — Phase 5.

The session only ever holds ``{product_id: quantity}`` with *string* keys
(the session serializer is JSON) and integer values: no price, no supplier,
no product name. Everything else is read from the database on every request,
so a guest cart can never go stale.
"""

from ..models import CART_MAX_QUANTITY, CART_MIN_QUANTITY

#: Session key holding the guest cart.
CART_SESSION_KEY = "cart"


def _save(request, cart):
    """Persist ``cart``; drop the key entirely when the cart is empty."""
    if cart:
        request.session[CART_SESSION_KEY] = {
            str(product_id): quantity for product_id, quantity in cart.items()
        }
    else:
        request.session.pop(CART_SESSION_KEY, None)


def get_session_cart(request):
    """Return the guest cart as ``{product_id: quantity}`` with int keys.

    Deliberately forgiving: anything that is not a positive product id with a
    quantity inside the allowed range is skipped instead of raising, so a
    hand-edited or outdated session can never produce a 500. The cleaned
    result is not written back on read (GET stays read-only) — the next write
    replaces the whole cart anyway.
    """
    raw = request.session.get(CART_SESSION_KEY)
    if not isinstance(raw, dict):
        return {}

    cart = {}
    for key, value in raw.items():
        try:
            product_id = int(key)
            quantity = int(value)
        except (TypeError, ValueError):
            continue
        if product_id <= 0 or not CART_MIN_QUANTITY <= quantity <= CART_MAX_QUANTITY:
            continue
        cart[product_id] = quantity
    return cart


def set_session_quantity(request, product_id, quantity):
    """Set the absolute ``quantity`` of ``product_id``.

    A quantity below the minimum removes the product. Returns the stored
    quantity (``0`` when it was removed).
    """
    cart = get_session_cart(request)
    if quantity < CART_MIN_QUANTITY:
        cart.pop(product_id, None)
        stored = 0
    else:
        stored = min(quantity, CART_MAX_QUANTITY)
        cart[product_id] = stored
    _save(request, cart)
    return stored


def add_session_quantity(request, product_id, quantity):
    """Add ``quantity`` to the amount already in the cart (capped at the max)."""
    cart = get_session_cart(request)
    stored = min(cart.get(product_id, 0) + quantity, CART_MAX_QUANTITY)
    cart[product_id] = stored
    _save(request, cart)
    return stored


def remove_session_item(request, product_id):
    """Remove ``product_id``; ``True`` when it was in the cart."""
    cart = get_session_cart(request)
    removed = cart.pop(product_id, None) is not None
    _save(request, cart)
    return removed


def clear_session_cart(request):
    """Empty the guest cart."""
    request.session.pop(CART_SESSION_KEY, None)


def session_cart_quantity(request):
    """Total number of items in the guest cart (used by the navbar badge)."""
    return sum(get_session_cart(request).values())