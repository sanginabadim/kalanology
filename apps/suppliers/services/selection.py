"""Effective supplier selection — Phase 4.

Picks the single best *supply channel* for a product out of all its
``SupplierProduct`` rows. Read-only: nothing here writes to the database, and
no supplier is ever hard-coded.

Rules, in order (MVP, deliberately simple):

1. the supplier must be active;
2. the supply row itself must be active;
3. the supplier must report the product as available;
4. higher ``Supplier.priority`` wins;
5. on equal priority the cheaper ``supplier_cost`` wins — a *known* cost always
   beats an unknown one, which is why the cost ordering is null-safe;
6. ``pk`` is the final tie-break so the result stays deterministic even when
   everything else is equal.

The resulting query is a single ``SELECT`` (``select_related`` pulls the
supplier in the same statement) and is served by the existing
``suppliers_prod_active_idx`` index on ``(product, is_active)``.
"""

from django.db.models import F

from ..models import SupplierProduct


def selectable_supplier_products_queryset():
    """Every *selectable* supply row, best first — unfiltered by product.

    The single definition of "which rows may win and in what order". The
    per-product helper below is just this queryset narrowed to one product, and
    list pages prefetch it (``Prefetch(..., to_attr=...)``) so that a page of
    products costs one query instead of one per product — with exactly the same
    rules, never a second copy of them.

    Callers that prefetch it must read the *first* row of the list, which is the
    same row :func:`get_effective_supplier_product` would return.
    """
    return (
        SupplierProduct.objects.select_related("supplier", "product")
        .filter(
            is_active=True,
            availability=SupplierProduct.Availability.AVAILABLE,
            supplier__is_active=True,
        )
        .order_by(
            "-supplier__priority",
            F("supplier_cost").asc(nulls_last=True),
            "pk",
        )
    )


def selectable_supplier_products(product):
    """Return ``product``'s valid supply channels, best first.

    Public because the ordering rule is worth inspecting and testing on its
    own; normal callers just need :func:`get_effective_supplier_product`.
    """
    return selectable_supplier_products_queryset().filter(product=product)



def get_effective_supplier_product(product):
    """Return the supply channel to buy ``product`` from, or ``None``.

    ``None`` means "no usable supplier right now" (no rows at all, or every row
    inactive / out of stock, or every supplier deactivated). It does **not**
    change the product: availability never deactivates or deletes anything.
    """
    return selectable_supplier_products(product).first()