"""Catalog models — hierarchical categories and supplier-independent products.

Supplier / SupplierProduct deliberately do NOT exist in this phase: a product
is pure catalog data (title, category, prices) and never holds
supplier-specific fields such as supplier sku, supplier price or stock.
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Length
from django.db.models.lookups import GreaterThanOrEqual, LessThanOrEqual

from .utils import (
    ALLOWED_IMAGE_EXTENSIONS,
    build_unique_slug,
    product_gallery_image_upload_to,
    product_main_image_upload_to,
    validate_image_size,
)
from .watermark import discard_output, prepare_image_for_save

# Shared by both image fields: extension whitelist + size limit.
# These are *field* validators, so they run wherever Django validates fields.
IMAGE_VALIDATORS = [
    FileExtensionValidator(allowed_extensions=ALLOWED_IMAGE_EXTENSIONS),
    validate_image_size,
]


class Category(models.Model):
    """Hierarchical, database-driven category.

    ``parent`` is a self-referencing foreign key, so any depth is representable
    (Mobile -> Samsung). The UI only renders two levels.
    """

    name = models.CharField(max_length=150, verbose_name="نام")
    slug = models.SlugField(
        max_length=160, unique=True, allow_unicode=True, verbose_name="آدرس"
    )
    parent = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="children",
        verbose_name="دسته والد",
    )
    description = models.TextField(blank=True, verbose_name="توضیحات")
    sort_order = models.PositiveIntegerField(default=0, verbose_name="ترتیب نمایش")
    is_active = models.BooleanField(default=True, verbose_name="فعال")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="به‌روزرسانی شده")

    # Safety bound for the ancestor walk performed in clean().
    MAX_DEPTH = 50

    class Meta:
        ordering = ["sort_order", "name", "pk"]
        verbose_name = "دسته‌بندی"
        verbose_name_plural = "دستهبندی‌ها"
        constraints = [
            models.CheckConstraint(
                condition=~Q(parent_id=F("id")),
                name="catalog_category_parent_not_self",
            ),
        ]

    def clean(self):
        """Logical validation: not its own parent, no parent cycles.

        Application-level only. ``save()`` never calls ``clean()``, and the
        database constraint above only blocks the direct self-parent case, so
        a longer cycle written straight through the ORM is still possible.
        """
        super().clean()
        if self.pk is not None and self.parent_id == self.pk:
            raise ValidationError({"parent": "یک دسته نمی‌تواند والد خودش باشد."})
        self._validate_no_parent_cycle()

    def _validate_no_parent_cycle(self):
        """Walk up the parent chain and reject cycles or absurd depth."""
        if self.parent_id is None:
            return

        seen = {self.pk} if self.pk is not None else set()
        node = self.parent
        depth = 0
        while node is not None:
            if depth >= self.MAX_DEPTH or node.pk in seen:
                raise ValidationError(
                    {"parent": "این رابطه باعث ایجاد حلقه در دستهبندی‌ها می‌شود."}
                )
            seen.add(node.pk)
            node = node.parent
            depth += 1

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = build_unique_slug(self, self.name, max_length=160)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Product(models.Model):
    """A sellable catalog product.

    Intentionally supplier-independent: no supplier price, sku, stock or
    external id. Supplier data arrives in a later phase via ``SupplierProduct``.
    """

    title = models.CharField(max_length=200, verbose_name="عنوان")
    slug = models.SlugField(
        max_length=220, unique=True, allow_unicode=True, verbose_name="آدرس"
    )
    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="products",
        verbose_name="دسته‌بندی",
    )
    brand = models.CharField(max_length=100, blank=True, verbose_name="برند")
    short_description = models.CharField(
        max_length=300, blank=True, verbose_name="توضیح کوتاه"
    )
    description = models.TextField(blank=True, verbose_name="توضیحات")
    main_image = models.ImageField(
        upload_to=product_main_image_upload_to,
        blank=True,
        validators=IMAGE_VALIDATORS,
        verbose_name="تصویر اصلی",
    )

    # Catalog prices. ``None`` means "not priced yet" and is never rendered as 0.
    selling_price = models.DecimalField(
        max_digits=12, decimal_places=0, null=True, blank=True, verbose_name="قیمت فروش"
    )
    discount_price = models.DecimalField(
        max_digits=12,
        decimal_places=0,
        null=True,
        blank=True,
        verbose_name="قیمت با تخفیف",
    )

    # Pricing policy reserved for the supplier-pricing phase. No pricing logic
    # is implemented in this phase.
    profit_margin_percent = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True, verbose_name="درصد سود"
    )
    min_profit_amount = models.DecimalField(
        max_digits=12,
        decimal_places=0,
        null=True,
        blank=True,
        verbose_name="حداقل مبلغ سود",
    )
    auto_update_price = models.BooleanField(
        default=True, verbose_name="به‌روزرسانی خودکار قیمت"
    )

    is_active = models.BooleanField(default=True, verbose_name="فعال")
    is_featured = models.BooleanField(default=False, verbose_name="ویژه")
    views_count = models.PositiveIntegerField(default=0, verbose_name="تعداد بازدید")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="بهروزرسانی شده")

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "محصول"
        verbose_name_plural = "محصول‌ها"
        indexes = [
            models.Index(
                fields=["is_active", "-created_at"], name="catalog_prod_active_idx"
            ),
        ]
        constraints = [
            # A discount only makes sense together with a selling price.
            # Null-safe: rows without prices always satisfy the constraint.
            models.CheckConstraint(
                condition=Q(discount_price__isnull=True)
                | (
                    Q(selling_price__isnull=False)
                    & Q(discount_price__lt=F("selling_price"))
                ),
                name="catalog_discount_price_lt_selling_price",
            ),
            models.CheckConstraint(
                condition=(Q(selling_price__isnull=True) | Q(selling_price__gte=0))
                & (Q(discount_price__isnull=True) | Q(discount_price__gte=0)),
                name="catalog_product_prices_non_negative",
            ),
        ]

    def clean(self):
        """Logical price validation with readable Persian messages.

        Django never calls this from ``save()``; the database constraints above
        are the real guarantee. This method only improves the form/admin
        experience.
        """
        super().clean()
        errors = {}

        if self.selling_price is not None and self.selling_price < 0:
            errors["selling_price"] = "قیمت فروش نمی‌تواند منفی باشد."
        if self.discount_price is not None and self.discount_price < 0:
            errors["discount_price"] = "قیمت با تخفیف نمی‌تواند منفی باشد."

        if self.discount_price is not None:
            if self.selling_price is None:
                errors["discount_price"] = (
                    "برای ثبت قیمت با تخفیف، ابتدا قیمت فروش را تعیین کنید."
                )
            elif self.discount_price >= self.selling_price:
                errors["discount_price"] = "قیمت با تخفیف باید کمتر از قیمت فروش باشد."

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        """Build the slug on first save, then watermark a new main image.

        Phase 15-A: ``prepare_image_for_save`` runs before the row is
        written so an unwatermarked image can never be published; if the
        underlying ``save()`` then fails, the freshly created watermark
        output is removed again (no orphan file).
        """
        if not self.slug:
            self.slug = build_unique_slug(self, self.title, max_length=220)
        watermark_output = prepare_image_for_save(self, "main_image")
        try:
            super().save(*args, **kwargs)
        except Exception:
            discard_output(self.main_image.storage, watermark_output)
            raise

    @property
    def has_discount(self):
        """True only when a valid discounted price is set."""
        return (
            self.discount_price is not None
            and self.selling_price is not None
            and self.discount_price < self.selling_price
        )

    @property
    def final_price(self):
        """Price to display, or ``None`` when no price is set yet."""
        if self.has_discount:
            return self.discount_price
        return self.selling_price

    @property
    def display_image(self):
        """Main image, falling back to the first active gallery image."""
        if self.main_image:
            return self.main_image
        active_images = getattr(self, "active_images", None)
        if active_images is None:
            active_images = [image for image in self.images.all() if image.is_active]
        return active_images[0].image if active_images else None

    def __str__(self):
        return self.title


class ProductImage(models.Model):
    """Extra gallery image for a product (the main image lives on Product)."""

    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="images", verbose_name="محصول"
    )
    image = models.ImageField(
        upload_to=product_gallery_image_upload_to,
        validators=IMAGE_VALIDATORS,
        verbose_name="تصویر",
    )
    alt_text = models.CharField(max_length=200, blank=True, verbose_name="متن جایگزین")
    sort_order = models.PositiveIntegerField(default=0, verbose_name="ترتیب نمایش")
    is_active = models.BooleanField(default=True, verbose_name="فعال")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name = "تصویر محصول"
        verbose_name_plural = "تصاویر محصول"

    def save(self, *args, **kwargs):
        """Watermark a newly attached gallery image (same choke point as
        ``Product.main_image`` — Phase 15-A). A processing failure stops
        the row from being written; a failed row write removes the fresh
        watermark output file again.
        """
        watermark_output = prepare_image_for_save(self, "image")
        try:
            super().save(*args, **kwargs)
        except Exception:
            discard_output(self.image.storage, watermark_output)
            raise

    def __str__(self):
        return f"{self.product.title} — {self.pk}"


# Review body limits, shared by the model constraint, the form and the tests so
# the rule can never drift between the layers.
MIN_REVIEW_BODY_LENGTH = 5
MAX_REVIEW_BODY_LENGTH = 2000


class ProductReview(models.Model):
    """A public, text-only review written by an authenticated customer.

    Reviews belong to the catalog domain (a review without its product has no
    meaning) and are published directly: there is no moderation state, no
    rating, and no soft delete. ``is_verified_purchase`` is decided exactly once
    — when the review is created — from the author's order history; it is never
    recomputed while a page is rendered.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="product_reviews",
        verbose_name="کاربر",
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="reviews",
        verbose_name="محصول",
    )
    body = models.TextField(verbose_name="متن نظر")
    is_verified_purchase = models.BooleanField(
        default=False, verbose_name="خریدار تأییدشده"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="به‌روزرسانی شده")

    class Meta:
        # Newest first; "-pk" keeps the order deterministic for equal timestamps.
        ordering = ["-created_at", "-pk"]
        verbose_name = "نظر محصول"
        verbose_name_plural = "نظرات محصول"
        constraints = [
            # One review per user per product, enforced by the database itself
            # (not merely by the create view).
            models.UniqueConstraint(
                fields=["user", "product"],
                name="catalog_review_unique_per_user_product",
            ),
            # Real integrity for the length rule. Written with expressions
            # because Django does not register the ``length`` lookup for
            # ``TextField`` (so ``Q(body__length__gte=...)`` cannot be used);
            # this form yields the same CHECK constraint and additionally lets
            # ``validate()`` catch violations in Python.
            models.CheckConstraint(
                condition=GreaterThanOrEqual(Length("body"), MIN_REVIEW_BODY_LENGTH)
                & LessThanOrEqual(Length("body"), MAX_REVIEW_BODY_LENGTH),
                name="catalog_review_body_length",
            ),
        ]
        indexes = [
            models.Index(
                fields=["product", "-created_at"],
                name="catalog_rev_prod_created_idx",
            ),
        ]

    @property
    def author_display(self):
        """A minimal public label for the author — never the full phone number.

        ``user`` is always fetched with ``select_related("user")`` on the
        review listing, so this costs no extra query.
        """
        phone = self.user.phone
        if len(phone) >= 7:
            return f"{phone[:4]}***{phone[-3:]}"
        return "کاربر کالانولوژی"

    def __str__(self):
        # ``user_id``/``product_id`` avoid an extra query when this is called
        # from the admin changelist.
        return f"{self.body[:40]} — {self.user_id}@{self.product_id}"