"""Supplier domain models — Phase 3.

Generic core only: ``Supplier`` and ``SupplierProduct``. Telegram / API /
Manual integrations are future *data sources* that will write normalized
values into these models (in a separate integrations app). No integration
logic, telegram fields or pricing engine lives here.
"""

from django.core.exceptions import ValidationError
from django.db import models

from apps.catalog.models import Product

from .utils import build_unique_slug


class Supplier(models.Model):
    """A product supplier, independent of how its data is received.

    ``priority`` is the single preference hint the selection logic uses: a
    higher value means "prefer this supplier" (see ``services/selection.py``).
    ``Meta.ordering`` is deliberately left alphabetical — priority only affects
    *which* supply channel is chosen, never how lists are displayed.
    """

    name = models.CharField(max_length=100, verbose_name="نام")
    slug = models.SlugField(
        max_length=120, unique=True, allow_unicode=True, verbose_name="آدرس"
    )
    description = models.TextField(blank=True, verbose_name="توضیحات")
    priority = models.IntegerField(
        default=0,
        verbose_name="اولویت",
        help_text="اولویت بالاتر یعنی ترجیح بیشتر هنگام انتخاب تأمین‌کننده.",
    )
    is_active = models.BooleanField(default=True, verbose_name="فعال")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="بهروزرسانی شده")

    # --- shipping configuration (Phase 6) ---
    # Fixed cost the store pays this supplier for shipping one eligible
    # order line (not per unit).
    shipping_cost = models.DecimalField(
        max_digits=14,
        decimal_places=0,
        null=True,
        blank=True,
        verbose_name="هزینه ارسال ثابت",
        help_text="همان تعداد تومان که برای ارسال محصولات این تأمین‌کننده هزینه است؛ برای تمام یکتای یک سفارش.",
    )
    # If True, the shipping cost is collected from the recipient at delivery
    # (cash on delivery). If False, the shipping cost is charged online at
    # checkout. Default False.
    shipping_is_cod = models.BooleanField(
        default=False,
        verbose_name="پس‌کرایی هزینه ارسال",
        help_text="اگر true، هزینه ارسال در زمان تحویل دریافت می‌شود؛ در غیر این صورت در مرحله خرید آنلاین پرداخت می‌شود.",
    )

    class Meta:
        ordering = ["name"]
        verbose_name = "تأمین‌کننده"
        verbose_name_plural = "تأمین‌کننده‌ها"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = build_unique_slug(self, self.name, max_length=120)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class SupplierProduct(models.Model):
    """The link between a catalog product and a supplier, with supply data.

    Ownership boundaries (kept deliberately separate):

    * ``supplier_cost`` / ``min_selling_price`` / ``max_selling_price``
      are *raw supplier data* — the cost we buy at and the selling range
      the supplier announced. They are **not** the store price.
    * ``availability`` is the reality reported by the supplier
      ("اتمام موجودی" in a future source becomes ``OUT_OF_STOCK``).
    * ``is_active`` is *our* internal decision to use or ignore this
      supply channel.

    Store/customer prices stay on ``catalog.Product`` (untouched here) and
    are only ever written by a future pricing engine — never by this model.
    """

    class Availability(models.TextChoices):
        AVAILABLE = "available", "موجود"
        OUT_OF_STOCK = "out_of_stock", "ناموجود"

    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="supplier_products",
        verbose_name="محصول",
    )
    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.CASCADE,
        related_name="supplier_products",
        verbose_name="تأمین‌کننده",
    )
    external_id = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name="شناسه نزد تأمین‌کننده",
        help_text="SKU یا کد کالا نزد این تأمین‌کننده؛ فقط در محدوده همان تأمین‌کننده یکتاست و می‌تواند خالی باشد.",
    )
    supplier_cost = models.DecimalField(
        max_digits=12,
        decimal_places=0,
        null=True,
        blank=True,
        verbose_name="قیمت خرید از تأمین‌کننده",
    )
    min_selling_price = models.DecimalField(
        max_digits=12,
        decimal_places=0,
        null=True,
        blank=True,
        verbose_name="حداقل قیمت فروش اعلامی",
    )
    max_selling_price = models.DecimalField(
        max_digits=12,
        decimal_places=0,
        null=True,
        blank=True,
        verbose_name="حداکثر قیمت فروش اعلامی",
    )
    availability = models.CharField(
        max_length=20,
        choices=Availability.choices,
        default=Availability.AVAILABLE,
        verbose_name="وضعیت موجودی",
    )
    is_active = models.BooleanField(default=True, verbose_name="فعال")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="بهروزرسانی شده")

    # --- shipping configuration (Phase 6) ---
    # Fixed cost the store pays this supplier for shipping one eligible
    # order line (not per unit).
    shipping_cost = models.DecimalField(
        max_digits=14,
        decimal_places=0,
        null=True,
        blank=True,
        verbose_name="هزینه ارسال ثابت",
        help_text="همان تعداد تومان که برای ارسال محصولات این تأمین‌کننده هزینه است؛ برای تمام یکتای یک سفارش.",
    )
    # If True, the shipping cost is collected from the recipient at delivery
    # (cash on delivery). If False, the shipping cost is charged online at
    # checkout. Default False.
    shipping_is_cod = models.BooleanField(
        default=False,
        verbose_name="پس‌کرایی هزینه ارسال",
        help_text="اگر true، هزینه ارسال در زمان تحویل دریافت می‌شود؛ در غیر این صورت در مرحله خرید آنلاین پرداخت می‌شود.",
    )

    class Meta:
        ordering = ["product_id", "supplier_id"]
        verbose_name = "تأمین محصول"
        verbose_name_plural = "تأمین محصولات"
        constraints = [
            # One row per (supplier, product) pair.
            models.UniqueConstraint(
                fields=["supplier", "product"],
                name="suppliers_unique_supplier_product",
            ),
            # ``external_id`` is unique *within* one supplier only; empty
            # values are exempt (a supplier may not use identifiers at all).
            models.UniqueConstraint(
                fields=["supplier", "external_id"],
                condition=~models.Q(external_id=""),
                name="suppliers_unique_external_id_per_supplier",
            ),
            # Null-safe pricing checks (same two-layer pattern as catalog).
            models.CheckConstraint(
                check=models.Q(supplier_cost__isnull=True)
                | models.Q(supplier_cost__gte=0),
                name="suppliers_cost_non_negative",
            ),
            models.CheckConstraint(
                check=models.Q(min_selling_price__isnull=True)
                | models.Q(min_selling_price__gte=0),
                name="suppliers_min_price_non_negative",
            ),
            models.CheckConstraint(
                check=models.Q(max_selling_price__isnull=True)
                | models.Q(max_selling_price__gte=0),
                name="suppliers_max_price_non_negative",
            ),
            models.CheckConstraint(
                check=(
                    models.Q(min_selling_price__isnull=True)
                    | models.Q(max_selling_price__isnull=True)
                    | models.Q(min_selling_price__lte=models.F("max_selling_price"))
                ),
                name="suppliers_min_price_lte_max_price",
            ),
        ]
        indexes = [
            # Main future query: "who supplies this product, active channels".
            models.Index(
                fields=["product", "is_active"], name="suppliers_prod_active_idx"
            ),
        ]

    def clean(self):
        """Application-level validation with Persian admin messages.

        Note: ``save()`` does **not** call ``clean()`` — the database
        constraints above are the hard guarantee; this is the friendly layer.
        """
        super().clean()
        errors = {}
        for field, label in (
            ("supplier_cost", "قیمت خرید"),
            ("min_selling_price", "حداقل قیمت فروش"),
            ("max_selling_price", "حداکثر قیمت فروش"),
        ):
            value = getattr(self, field)
            if value is not None and value < 0:
                errors[field] = f"{label} نمی‌تواند منفی باشد."
        if (
            self.min_selling_price is not None
            and self.max_selling_price is not None
            and self.min_selling_price > self.max_selling_price
        ):
            errors["min_selling_price"] = (
                "حداقل قیمت فروش نمی‌تواند از حداکثر آن بیشتر باشد."
            )
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"{self.product} — {self.supplier}"
