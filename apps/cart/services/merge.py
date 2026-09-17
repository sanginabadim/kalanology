"""Guest → user cart hand-over, run once right after login (Phase 5).

Kept out of the accounts app on purpose: accounts only calls
:func:`merge_session_cart_into_user` and never knows how a cart works.
"""

from dataclasses import dataclass

from django.db import transaction

from apps.catalog.models import Product

from ..models import CART_MAX_QUANTITY, CartItem
from .cart import get_or_create_user_cart
from .session_cart import CART_SESSION_KEY, get_session_cart


@dataclass(frozen=True)
class MergeReport:
    """What happened to the guest cart (used for the post-login message)."""

    added: int = 0
    merged: int = 0
    skipped: int = 0

    @property
    def total(self):
        """Number of guest rows that reached the stored cart."""
        return self.added + self.merged


def merge_session_cart_into_user(request, user, guest_cart=None):
    """Move ``guest_cart`` into the stored cart of ``user``.

    ``guest_cart`` is normally the snapshot the caller took *before*
    ``auth_login()``, because login may flush a session that belonged to
    somebody else. Rules:

    * an existing row grows: ``min(existing + guest, max)``;
    * a row is created for a product that is not in the cart yet;
    * products that no longer exist or are inactive are skipped and counted;
    * a product without an effective supplier *is* carried over, so the user
      sees it marked as unavailable and can remove it (and its price is simply
      not counted);
    * the session key is dropped afterwards, which makes the merge idempotent:
      a second login cannot add the same quantities again.
    """
    if guest_cart is None:
        guest_cart = get_session_cart(request)

    report = MergeReport()

    if guest_cart:
        with transaction.atomic():
            cart = get_or_create_user_cart(user)
            existing = {item.product_id: item for item in cart.items.all()}
            products = {
                product.pk: product
                for product in Product.objects.filter(pk__in=guest_cart.keys())
            }

            added = merged = skipped = 0
            for product_id in sorted(guest_cart):  # deterministic order
                quantity = guest_cart[product_id]
                product = products.get(product_id)
                if product is None or not product.is_active:
                    skipped += 1
                    continue

                item = existing.get(product_id)
                if item is None:
                    CartItem.objects.create(
                        cart=cart,
                        product=product,
                        quantity=min(quantity, CART_MAX_QUANTITY),
                    )
                    added += 1
                else:
                    item.quantity = min(item.quantity + quantity, CART_MAX_QUANTITY)
                    item.save(update_fields=["quantity", "updated_at"])
                    merged += 1

            report = MergeReport(added=added, merged=merged, skipped=skipped)

    request.session.pop(CART_SESSION_KEY, None)
    return report