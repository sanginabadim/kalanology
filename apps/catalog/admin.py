"""Admin configuration for the catalog application."""

from django.contrib import admin

from apps.suppliers.admin import ProductSupplyInline

from .models import Category, Product, ProductImage


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    """Admin for the hierarchical categories."""

    list_display = ("name", "parent", "sort_order", "is_active")
    list_filter = ("is_active", "parent")
    search_fields = ("name", "slug")
    list_editable = ("is_active", "sort_order")
    ordering = ("sort_order", "name")
    # Slugs are generated automatically for Persian titles, so
    # ``prepopulated_fields`` (ASCII-only JavaScript slugify) is not used.
    readonly_fields = ("created_at", "updated_at")


class ProductImageInline(admin.TabularInline):
    """Gallery images edited together with their product."""

    model = ProductImage
    fields = ("image", "alt_text", "sort_order", "is_active")
    extra = 1
    ordering = ("sort_order", "id")


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    """Admin for catalog products."""

    list_display = (
        "title",
        "category",
        "brand",
        "selling_price",
        "is_active",
        "is_featured",
        "views_count",
        "created_at",
    )
    list_editable = ("is_active", "is_featured")
    list_filter = ("is_active", "is_featured", "auto_update_price", "category")
    search_fields = ("title", "slug", "brand")
    readonly_fields = ("views_count", "created_at", "updated_at")
    list_select_related = ("category",)
    inlines = (ProductImageInline, ProductSupplyInline)