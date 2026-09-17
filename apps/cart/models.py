"""Shopping-cart models — Phase 5.

``Cart`` / ``CartItem`` are the *stored* cart of an authenticated user only:
guests are served by the session cart in ``services/session_cart.py``.

Two boundaries are deliberate:

* a cart row references a ``Product`` and nothing else — the effective
  supplier is dynamic and is resolved on every read through
  ``apps.suppliers.services.selection``;
* no price is stored anywhere in this app — prices are calculated on every
  read through ``apps.suppliers.services.pricing``. Real snapshots
  (supplier, purchase price, product name) belong to the future Order phase.
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

#: Quantity limits — the single source of truth for forms, services and the
#: database constraint below.
CART_MIN_QUANTITY = 1
CART_MAX_QUANTITY = 99

#: Guest (session) carts only: maximum number of *distinct* products. Keeps a
#: guest cart small without introducing a database-backed guest cart.
CART_MAX_DISTINCT_ITEMS = 50


class Cart(models.Model):
    """The stored cart of one user (one cart per user, enforced by the field)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="cart",
        verbose_name="کاربر",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="به‌روزرسانی شده")

    class Meta:
        verbose_name = "سبد خرید"
        verbose_name_plural = "سبدهای خرید"

    def __str__(self):
        return f"سبد خرید {self.user}"


class CartItem(models.Model):
    """One product inside a cart, identified by ``(cart, product)``.

    Temporary data: ``product`` cascades, so an admin can still delete a
    product that happens to sit in somebody's cart.
    """

    cart = models.ForeignKey(
        Cart,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="سبد خرید",
    )
    product = models.ForeignKey(
        "catalog.Product",
        on_delete=models.CASCADE,
        related_name="cart_items",
        verbose_name="محصول",
    )
    quantity = models.PositiveSmallIntegerField(
        default=CART_MIN_QUANTITY, verbose_name="تعداد"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="بهروزرسانی شده")

    class Meta:
        # Insertion order: the user sees the cart in the order they filled it.
        ordering = ["id"]
        verbose_name = "قلم سبد خرید"
        verbose_name_plural = "اقلام سبد خرید"
        constraints = [
            # One row per product per cart.
            models.UniqueConstraint(
                fields=["cart", "product"], name="cart_unique_cart_product"
            ),
            # Quantity is always 1..99, whatever writes the row.
            models.CheckConstraint(
                condition=Q(quantity__gte=CART_MIN_QUANTITY)
                & Q(quantity__lte=CART_MAX_QUANTITY),
                name="cart_item_quantity_range",
            ),
        ]

    def clean(self):
        """Friendly Persian validation layer.

        ``save()`` does **not** call ``clean()`` — the database constraint
        above is the real guarantee; this only improves forms/admin.
        """
        super().clean()
        if not CART_MIN_QUANTITY <= self.quantity <= CART_MAX_QUANTITY:
            raise ValidationError(
                {
                    "quantity": (
                        f"تعداد باید بین {CART_MIN_QUANTITY} و {CART_MAX_QUANTITY} باشد."
                    )
                }
            )

    def __str__(self):
        return f"{self.product} × {self.quantity}"