"""Minimal admin for the cart application (inspection/debugging only)."""

from django.contrib import admin

from .models import Cart, CartItem


class CartItemInline(admin.TabularInline):
    """Cart rows edited together with their cart."""

    model = CartItem
    fields = ("product", "quantity")
    extra = 0
    ordering = ("id",)


@admin.register(Cart)
class CartAdmin(admin.ModelAdmin):
    """Admin for stored carts."""

    list_display = ("user", "created_at", "updated_at")
    search_fields = ("user__phone",)
    list_select_related = ("user",)
    readonly_fields = ("created_at", "updated_at")
    inlines = (CartItemInline,)


@admin.register(CartItem)
class CartItemAdmin(admin.ModelAdmin):
    """Admin for individual cart rows (handy when debugging a cart)."""

    list_display = ("cart", "product", "quantity", "created_at")
    search_fields = ("product__title", "cart__user__phone")
    list_select_related = ("cart__user", "product")
    list_filter = ("cart__user",)
    readonly_fields = ("created_at", "updated_at")