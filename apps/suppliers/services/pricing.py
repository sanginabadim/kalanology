"""Effective selling price — Phase 4.

**Calculation only.** The returned value is never stored: in this phase
``Product.selling_price`` keeps being edited by hand, and the pricing-policy
fields reserved on ``Product`` (``auto_update_price``,
``profit_margin_percent``, ``min_profit_amount``) are ignored on purpose.
Automatic price synchronisation is a later phase.

Domain meaning of the three supplier amounts:

* ``supplier_cost`` — what *we* pay the supplier (selection only, never the
  customer price);
* ``min_selling_price`` / ``max_selling_price`` — the selling window the
  supplier announced. Our own price has to fit inside it, which is all this
  module does: clamp the store price into that window.
"""

from .selection import get_effective_supplier_product


def get_effective_price(product, supplier_product=None):
    """Return the store price for ``product`` after clamping, or ``None``.

    * ``None`` when the product has no price of its own (``final_price`` is
      ``None``) — even if a perfectly valid supplier exists, because this phase
      does not invent prices;
    * the product's own ``final_price`` when no valid supplier exists;
    * the product's own ``final_price`` when it already sits inside the
      announced window;
    * ``min_selling_price`` when the price is below the window;
    * ``max_selling_price`` when the price is above the window.

    A missing bound means the window is open on that side (``min=None`` → no
    lower bound, ``max=None`` → no upper bound, both ``None`` → no clamping).

    Pass ``supplier_product`` when the caller already resolved it (see
    :func:`apps.suppliers.services.selection.get_effective_supplier_product`)
    to skip the extra selection query. ``None`` here simply means "resolve it",
    which is not ambiguous: an unresolved *and* a non-existing supplier both
    end up returning the product's own price.
    """
    price = product.final_price
    if price is None:
        return None

    if supplier_product is None:
        supplier_product = get_effective_supplier_product(product)
    if supplier_product is None:
        return price

    if (
        supplier_product.min_selling_price is not None
        and price < supplier_product.min_selling_price
    ):
        return supplier_product.min_selling_price
    if (
        supplier_product.max_selling_price is not None
        and price > supplier_product.max_selling_price
    ):
        return supplier_product.max_selling_price
    return price