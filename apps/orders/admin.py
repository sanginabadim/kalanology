"""Admin for orders.

An order is a document: everything except ``status`` is read-only here, and the
order lines cannot be added or deleted by hand (they are created by checkout).
No dashboard, no reports, no bulk actions.
"""

from django.contrib import admin

from .models import Order, OrderItem

ORDER_ITEM_FIELDS = (
    "product_title",
    "supplier_name",
    "purchase_price",
    "unit_price",
    "quantity",
    "line_total",
)


class OrderItemInline(admin.TabularInline):
    """Order lines, shown read-only next to their order."""

    model = OrderItem
    fields = ORDER_ITEM_FIELDS
    readonly_fields = ORDER_ITEM_FIELDS
    extra = 0
    can_delete = False
    ordering = ("id",)

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    """Orders with a hand-editable status and immutable snapshots."""

    list_display = ("number", "user", "status", "total_price", "created_at")
    list_editable = ("status",)
    list_filter = ("status", "created_at")
    search_fields = ("number", "phone", "full_name", "user__phone")
    list_select_related = ("user",)
    date_hierarchy = "created_at"
    readonly_fields = (
        "number",
        "user",
        "full_name",
        "phone",
        "province",
        "city",
        "address",
        "postal_code",
        "note",
        "items_total",
        "total_price",
        "created_at",
        "updated_at",
    )
    fieldsets = (
        (None, {"fields": ("number", "user", "status")}),
        (
            "اطلاعات گیرنده",
            {
                "fields": (
                    "full_name",
                    "phone",
                    "province",
                    "city",
                    "address",
                    "postal_code",
                    "note",
                )
            },
        ),
        ("مبالغ", {"fields": ("items_total", "total_price")}),
        ("تاریخ‌ها", {"fields": ("created_at", "updated_at")}),
    )
    inlines = (OrderItemInline,)


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    """Order lines, handy for support/debugging."""

    list_display = ("order", "product_title", "supplier_name", "quantity", "line_total")
    search_fields = ("product_title", "supplier_name", "order__number")
    list_select_related = ("order",)
    readonly_fields = ORDER_ITEM_FIELDS + ("order", "product", "supplier", "created_at")

    def has_add_permission(self, request):
        return False