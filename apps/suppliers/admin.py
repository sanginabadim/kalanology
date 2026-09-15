"""Admin configuration for the suppliers application."""

from django.contrib import admin

from .models import Supplier, SupplierProduct

SUPPLY_FIELDS = (
    "external_id",
    "supplier_cost",
    "min_selling_price",
    "max_selling_price",
    "availability",
    "is_active",
)


class SupplierProductInline(admin.TabularInline):
    """Supply rows edited from the supplier page (product chosen per row)."""

    model = SupplierProduct
    fields = ("product",) + SUPPLY_FIELDS
    extra = 0
    ordering = ("product__title",)


class ProductSupplyInline(admin.TabularInline):
    """Supply rows edited from the catalog product page (supplier per row)."""

    model = SupplierProduct
    fields = ("supplier",) + SUPPLY_FIELDS
    extra = 0
    ordering = ("supplier__name",)


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):
    """Admin for suppliers with their product supply rows inline."""

    list_display = ("name", "slug", "priority", "is_active", "created_at")
    list_editable = ("priority", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name", "slug", "description")
    ordering = ("name",)
    # Slugs are generated automatically for Persian names, so
    # ``prepopulated_fields`` (ASCII-only JavaScript slugify) is not used.
    readonly_fields = ("created_at", "updated_at")
    inlines = (SupplierProductInline,)
