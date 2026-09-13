"""Admin configuration for the custom user model."""

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import OTPVerification, User


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    model = User

    list_display = ("phone", "is_seller", "is_active", "is_staff", "created_at")
    list_filter = ("is_seller", "is_active", "is_staff", "is_superuser")
    search_fields = ("phone",)
    ordering = ("-created_at",)

    fieldsets = (
        (None, {"fields": ("phone", "password")}),
        ("فروشنده", {"fields": ("is_seller",)}),
        (
            "دسترسی‌ها",
            {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")},
        ),
        (
            "تاریخ‌ها",
            {"fields": ("last_login", "created_at", "updated_at")},
        ),
    )
    readonly_fields = ("created_at", "updated_at", "last_login")

    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("phone", "password1", "password2", "is_seller"),
            },
        ),
    )


@admin.register(OTPVerification)
class OTPVerificationAdmin(admin.ModelAdmin):
    """Read-only view of OTP records (debugging/audit only)."""

    list_display = (
        "phone",
        "created_at",
        "expires_at",
        "attempts",
        "is_used",
        "ip_address",
    )
    list_filter = ("is_used",)
    search_fields = ("phone",)
    readonly_fields = (
        "phone",
        "code_hash",
        "created_at",
        "expires_at",
        "attempts",
        "is_used",
        "ip_address",
        "user_agent",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False