"""Order models — Phase 6.

An ``Order`` is a historical document. Everything the customer saw and agreed
to — recipient details, product names, supplier names, purchase and selling
prices — is *copied* into the order, so the document stays readable and
correct even if a product, a supplier or a price changes later. That is why
the two foreign keys on ``OrderItem`` are ``SET_NULL``: the link may vanish,
the snapshot must not.

Nothing in this app calculates a price. Prices are read from the Phase 4
services at checkout time and then frozen here — that frozen copy is the whole
point of an order.

No payment data (gateway authority, reference id, paid_at) exists in this
phase: orders are created as ``pending_payment`` and an admin changes the
status by hand.
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class OrderStatus(models.TextChoices):
    """Lifecycle of an order. Deliberately simple — no state machine yet."""

    PENDING_PAYMENT = "pending_payment", "در انتظار پرداخت"
    PAID = "paid", "پرداخت شده"
    PROCESSING = "processing", "در حال پردازش"
    SHIPPED = "shipped", "ارسال شده"
    DELIVERED = "delivered", "تحویل شده"
    CANCELED = "canceled", "لغو شده"


class Order(models.Model):
    """A placed order: who receives it, and what it costs."""

    number = models.CharField(max_length=32, unique=True, verbose_name="شماره سفارش")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="orders",
        verbose_name="کاربر",
    )
    status = models.CharField(
        max_length=20,
        choices=OrderStatus.choices,
        default=OrderStatus.PENDING_PAYMENT,
        verbose_name="وضعیت",
    )

    # --- recipient snapshot (the user has no stored address in this phase) ---
    full_name = models.CharField(max_length=150, verbose_name="نام گیرنده")
    phone = models.CharField(max_length=15, verbose_name="شماره تماس گیرنده")
    province = models.CharField(max_length=100, verbose_name="استان")
    city = models.CharField(max_length=100, verbose_name="شهر")
    address = models.TextField(verbose_name="نشانی")
    postal_code = models.CharField(
        max_length=10, blank=True, default="", verbose_name="کد پستی"
    )
    note = models.TextField(blank=True, default="", verbose_name="توضیحات")

    # --- money: always Decimal, always calculated on the server ---
    items_total = models.DecimalField(
        max_digits=14, decimal_places=0, verbose_name="جمع کالاها"
    )
    # total_price: kept for backward compatibility with existing code,
    # tests and consumers. Equals order_total in the new model.
    total_price = models.DecimalField(
        max_digits=14, decimal_places=0, default=0, verbose_name="مبلغ کل"
    )
    # discount_total: total discount applied (0 if no discount policy).
    discount_total = models.DecimalField(
        max_digits=14,
        decimal_places=0,
        default=0,
        verbose_name="مبلغ تخفیف",
    )
    # items_net_total: items_total - discount_total.
    items_net_total = models.DecimalField(
        max_digits=14, decimal_places=0, default=0, verbose_name="مجموع کالا پس از تخفیف"
    )
    # shipping snapshot: split online (paid at checkout) and COD (paid at
    # delivery).
    shipping_online_total = models.DecimalField(
        max_digits=14,
        decimal_places=0,
        default=0,
        verbose_name="هزینه ارسال آنلاین",
    )
    shipping_cod_total = models.DecimalField(
        max_digits=14,
        decimal_places=0,
        default=0,
        verbose_name="هزینه ارسال پس‌کرایه",
    )
    # Derived totals.
    shipping_total = models.DecimalField(
        max_digits=14,
        decimal_places=0,
        default=0,
        verbose_name="مجموع هزینه ارسال",
    )
    order_total = models.DecimalField(
        max_digits=14, decimal_places=0, default=0, verbose_name="مبلغ کل سفارش"
    )
    # Amount that must be paid online at the gateway (products net + online
    # shipping). This is the amount sent to ZarinPal in Request.
    online_payable = models.DecimalField(
        max_digits=14,
        decimal_places=0,
        default=0,
        verbose_name="مبلغ قابل پرداخت آنلاین",
    )
    # Amount collected at delivery for shipping only (COD shipping).
    cod_due = models.DecimalField(
        max_digits=14, decimal_places=0, default=0, verbose_name="مبلغ پس‌کرایه ارسال"
    )

    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="به‌روزرسانی شده")
    # Optimistic concurrency token. Incremented atomically on every Order
    # column mutation (Admin status change, StartPayment, Verify). Never
    # incremented when no Order column changes.
    version = models.PositiveIntegerField(
        default=1,
        verbose_name="نسخه",
        help_text="Optimistic concurrency version. Incremented on every Order column mutation.",
    )

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "سفارش"
        verbose_name_plural = "سفارش‌ها"
        # Only "money is never negative" is pinned here. ``total_price`` is
        # intentionally NOT forced to equal ``items_total``: shipping, tax,
        # discounts and coupons will be added in later phases.
        constraints = [
            models.CheckConstraint(
                condition=Q(items_total__gte=0),
                name="orders_items_total_non_negative",
            ),
            models.CheckConstraint(
                condition=Q(total_price__gte=0),
                name="orders_total_price_non_negative",
            ),
        ]

    def __str__(self):
        return f"سفارش {self.number}"


class PaymentStatus(models.TextChoices):
    """Lifecycle of a payment attempt."""

    STARTED = "started", "شروع شده"
    VERIFYING = "verifying", "در حال تایید"
    VERIFIED = "verified", "تایید شده"
    FAILED = "failed", "ناموفق"
    AMBIGUOUS = "ambiguous", "مشابه"


class PaymentAttempt(models.Model):
    """One attempt to pay an order through ZarinPal.

    ``amount``, ``currency``, ``order`` and ``user`` are immutable after
    creation. ``authority`` may be assigned exactly once, under a conditional
    guard requiring STARTED and authority IS NULL.
    """

    order = models.ForeignKey(
        Order,
        on_delete=models.PROTECT,
        related_name="payment_attempts",
        verbose_name="سفارش",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="payment_attempts",
        verbose_name="کاربر",
    )
    authority = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        unique=True,
        verbose_name="اتوریتِ زرین‌پال",
    )
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=0,
        verbose_name="مبلغ",
    )
    currency = models.CharField(
        max_length=3,
        default="IRT",
        verbose_name="واحد پولی",
    )
    status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.STARTED,
        verbose_name="وضعیت",
    )
    ref_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        verbose_name="شماره مرجع",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    verified_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="تایید شده در",
    )

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "دفعهٔ پرداخت"
        verbose_name_plural = "دفعات پرداخت"
        constraints = [
            # At most one unresolved attempt per Order (STARTED / VERIFYING /
            # AMBIGUOUS). ``authority`` IS NULL rows are excluded so multiple
            # STARTED rows without an authority are permitted.
            models.UniqueConstraint(
                fields=["order"],
                condition=Q(status__in=[PaymentStatus.STARTED, PaymentStatus.VERIFYING, PaymentStatus.AMBIGUOUS]),
                name="payment_attempt_unique_unresolved_per_order",
            ),
        ]

    def __str__(self):
        return f"دفعهٔ پرداخت {self.pk} برای سفارش {self.order.number}"


class OrderItem(models.Model):
    """One line of an order, frozen at checkout time.

    ``product`` / ``supplier`` are convenience links that may disappear
    (``SET_NULL``); ``product_title`` / ``supplier_name`` are the snapshot the
    document is actually read from.
    """

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="سفارش",
    )
    product = models.ForeignKey(
        "catalog.Product",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_items",
        verbose_name="محصول",
    )
    supplier = models.ForeignKey(
        "suppliers.Supplier",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_items",
        verbose_name="تأمین‌کننده",
    )

    # --- text snapshot ---
    product_title = models.CharField(max_length=200, verbose_name="نام محصول")
    product_slug = models.CharField(
        max_length=220, blank=True, default="", verbose_name="آدرس محصول"
    )
    supplier_name = models.CharField(
        max_length=100, blank=True, default="", verbose_name="نام تأمین‌کننده"
    )
    # The product identifier at the supplier, as it was when the order was
    # placed — what a future fulfilment flow needs, even if the supply row
    # changes or disappears later (no FK on purpose).
    supplier_external_id = models.CharField(
        max_length=255, blank=True, default="", verbose_name="شناسه محصول نزد تأمین‌کننده"
    )

    # --- money snapshot (``purchase_price`` may be unknown, like the source) ---
    purchase_price = models.DecimalField(
        max_digits=12,
        decimal_places=0,
        null=True,
        blank=True,
        verbose_name="قیمت خرید از تأمین‌کننده",
    )
    unit_price = models.DecimalField(
        max_digits=12, decimal_places=0, verbose_name="قیمت فروش واحد"
    )
    quantity = models.PositiveSmallIntegerField(verbose_name="تعداد")
    line_total = models.DecimalField(
        max_digits=14, decimal_places=0, verbose_name="جمع این قلم"
    )
    # shipping_share: portion of the supplier's shipping cost assigned to
    # this line, snapshotted at checkout (Phase 6).
    shipping_share = models.DecimalField(
        max_digits=14,
        decimal_places=0,
        default=0,
        verbose_name="سهم هزینه ارسال",
    )

    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")

    class Meta:
        ordering = ["id"]
        verbose_name = "قلم سفارش"
        verbose_name_plural = "اقلام سفارش"
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gte=1),
                name="orders_item_quantity_positive",
            ),
            models.CheckConstraint(
                condition=Q(unit_price__gte=0),
                name="orders_item_unit_price_non_negative",
            ),
            models.CheckConstraint(
                condition=Q(line_total__gte=0),
                name="orders_item_line_total_non_negative",
            ),
            models.CheckConstraint(
                condition=Q(purchase_price__isnull=True) | Q(purchase_price__gte=0),
                name="orders_item_purchase_price_non_negative",
            ),
            # The stored line total must always match price × quantity.
            models.CheckConstraint(
                condition=Q(line_total=F("unit_price") * F("quantity")),
                name="orders_item_line_total_matches",
            ),
        ]

    def __str__(self):
        return f"{self.product_title} × {self.quantity}"


class ShipmentStatus(models.TextChoices):
    """Lifecycle of a shipment."""

    PENDING = "pending", "در انتظار"
    SHIPPED = "shipped", "ارسال شده"
    DELIVERED = "delivered", "تحویل شده"
    RETURNED = "returned", "مرجوع"


class Shipment(models.Model):
    """One shipment per (order, supplier) pair."""

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="shipments",
        verbose_name="سفارش",
    )
    supplier = models.ForeignKey(
        "suppliers.Supplier",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shipments",
        verbose_name="تأمین‌کننده",
    )
    supplier_name = models.CharField(
        max_length=150, blank=True, default="", verbose_name="نام تأمین‌کننده"
    )
    tracking_code = models.CharField(
        max_length=64, blank=True, default="", verbose_name="کد رهگیری"
    )
    status = models.CharField(
        max_length=20,
        choices=ShipmentStatus.choices,
        default=ShipmentStatus.PENDING,
        verbose_name="وضعیت",
    )
    # Whether the customer chose cash-on-delivery for this shipment's shipping
    # cost. Snapshotted at checkout (Phase 6).
    is_cod = models.BooleanField(
        default=False,
        verbose_name="پس‌کرایه",
        help_text="اگر true، هزینهٔ ارسال این محموله در زمان تحویل دریافت می‌شود.",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="به‌روزرسانی شده")

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "ارسال"
        verbose_name_plural = "ارسال‌ها"
        constraints = [
            models.UniqueConstraint(
                fields=["order", "supplier"],
                name="orders_shipment_unique_order_supplier",
            ),
        ]

    def __str__(self):
        return f"{self.order.number} — {self.supplier_name}"
