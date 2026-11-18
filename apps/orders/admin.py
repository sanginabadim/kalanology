"""Admin for orders.

An order is a document: everything except ``status`` is read-only here, and the
order lines cannot be added or deleted by hand (they are created by checkout).
No dashboard, no reports, no bulk actions.

Concurrency protection (v8.3.2):
- ``list_editable`` does NOT include ``status`` (status changes only through
  the full change form with token + Version + select_for_update protection).
- ``OrderAdminForm`` carries a signed hidden ``_zarinpal_orig_token`` bound to
  Order ID, admin user ID, and original Order Version.
- GET Change View generates the token; POST validates it against the locked
  Order row (select_for_update inside Django's existing transaction.atomic).
- save_model() conditionally increments Order Version only when a permitted
  field actually changes.
- OrderEditConflict escapes Django's atomic boundary → message_user() + redirect.
"""

import uuid
from django import forms
from django.contrib import admin, messages
from django.core.signing import BadSignature, SignatureExpired, loads
from django.db import transaction
from django.db.models import F
from django.shortcuts import redirect
from django.urls import reverse

from .models import Order, OrderItem, Shipment

ORDER_ITEM_FIELDS = (
    "product_title",
    "supplier_name",
    "purchase_price",
    "unit_price",
    "quantity",
    "line_total",
    "shipping_share",
)


class OrderEditConflict(Exception):
    """Raised when a concurrent modification is detected during Admin save."""


class OrderAdminForm(forms.ModelForm):
    """ModelForm for OrderAdmin with a signed hidden concurrency token.

    The token is required=False so the Add View can validate without it.
    On Change View POST, clean__zarinpal_orig_token() validates signature,
    expiry (15 min), payload structure, required keys and data types.
    Request-aware binding (Order ID, admin user ID, original Version) is
    validated in OrderAdmin.save_model().
    """

    _zarinpal_orig_token = forms.CharField(
        widget=forms.HiddenInput(),
        required=False,
    )

    class Meta:
        model = Order
        fields = ("status",)

    def clean__zarinpal_orig_token(self):
        token = self.cleaned_data.get("_zarinpal_orig_token")
        if not token:
            return None  # Add View — no token required
        try:
            payload = loads(token, salt="kalanology.orders.admin.token", max_age=900)
        except SignatureExpired:
            raise forms.ValidationError("فرم منقضی شده است؛ لطفاً صفحه را ب Flüchtید.")
        except BadSignature:
            raise forms.ValidationError("توکن نامعتبر یا دستکاری‌شده است.")
        if not isinstance(payload, dict):
            raise forms.ValidationError("درگاه نامعتبر است.")
        required = ("order_pk", "admin_user_pk", "version", "form_id", "iat")
        missing = [k for k in required if k not in payload]
        if missing:
            raise forms.ValidationError("توکن ناقص است.")
        for key in ("order_pk", "admin_user_pk", "version", "iat"):
            if not isinstance(payload[key], int) or isinstance(payload[key], bool):
                raise forms.ValidationError("توکن نامعتبر است.")
        if not isinstance(payload["form_id"], str):
            raise forms.ValidationError("توکن نامعتبر است.")
        return payload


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

    list_display = ("number", "user", "status", "total_price", "shipping_total", "online_payable", "cod_due", "created_at")
    # list_editable does NOT include "status" — status changes only through
    # the full change form with token + Version + select_for_update protection.
    list_editable = ()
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
        "discount_total",
        "items_net_total",
        "shipping_online_total",
        "shipping_cod_total",
        "shipping_total",
        "order_total",
        "online_payable",
        "cod_due",
        "created_at",
        "updated_at",
        "version",
    )
    form = OrderAdminForm
    fieldsets = (
        (None, {"fields": ("number", "user", "status", "_zarinpal_orig_token")}),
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
        ("مبالغ", {"fields": (
            "items_total",
            "total_price",
            "discount_total",
            "items_net_total",
            "shipping_online_total",
            "shipping_cod_total",
            "shipping_total",
            "order_total",
            "online_payable",
            "cod_due",
        )}),
        ("تاریخ‌ها", {"fields": ("created_at", "updated_at", "version")}),
    )
    inlines = (OrderItemInline,)

    def get_form(self, request, obj=None, change=False, **kwargs):
        form_class = super().get_form(request, obj, change=change, **kwargs)
        # Generate a signed token only for GET Change View (change=True, obj exists).
        if request.method == "GET" and change and obj is not None:
            import time
            from django.core.signing import dumps

            payload = {
                "order_pk": obj.pk,
                "admin_user_pk": request.user.pk,
                "version": obj.version,
                "form_id": str(uuid.uuid4()),
                "iat": int(time.time()),
            }
            token = dumps(payload, salt="kalanology.orders.admin.token")
            # Isolate the token to this request's form class.
            class RequestBoundOrderAdminForm(form_class):
                pass

            RequestBoundOrderAdminForm.base_fields[
                "_zarinpal_orig_token"
            ].initial = token

            return RequestBoundOrderAdminForm
        return form_class

    def get_object(self, request, object_id, from_field=None):
        # On POST Change View, acquire a row-level lock before the Version
        # is trusted. GET and Add delegate to super() unchanged.
        if request.method == "POST" and object_id is not None:
            queryset = self.get_queryset(request).select_for_update()
            model = queryset.model
            field = model._meta.pk
            try:
                object_id = field.to_python(object_id)
                return queryset.get(**{field.name: object_id})
            except (model.DoesNotExist, ValueError):
                return None
        return super().get_object(request, object_id, from_field)

    def save_model(self, request, obj, form, change):
        # Add View: standard Django persistence, no token required.
        if not change:
            return super().save_model(request, obj, form, change)

        # Change View: token and concurrency validation required.
        payload = form.cleaned_data.get("_zarinpal_orig_token")
        if payload is None:
            raise OrderEditConflict("توکن موجود نیست؛ لطفاً فرم را دوباره باز کنید.")

        # Request-aware claim validation against the locked obj.
        if payload["order_pk"] != obj.pk:
            raise OrderEditConflict("توکن برای سفارش دیگری است.")
        if payload["admin_user_pk"] != request.user.pk:
            raise OrderEditConflict("توکن برای کاربر دیگر است.")
        if payload["version"] != obj.version:
            raise OrderEditConflict("سفارش توسط عملیات دیگری تغییر شده است.")

        # Conditional Version increment only if a permitted field changed.
        if "status" in form.changed_data:
            rows = Order.objects.filter(
                pk=obj.pk,
                version=obj.version,
            ).update(version=F("version") + 1, status=form.cleaned_data["status"])
            if rows == 0:
                raise OrderEditConflict("سفارش توسط عملیات دیگری تغییر شده است.")
            obj.version = obj.version + 1
        # No-op: Version equality already validated; no increment, no write.

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        # Preserve the standard Django Admin lifecycle.  Only wrap super()
        # in a try/except so OrderEditConflict escapes Django's atomic
        # boundary → rollback → message_user() → redirect (no HTTP 500).
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except OrderEditConflict as exc:
            self.message_user(request, str(exc), level=messages.ERROR)
            url = reverse(
                "admin:orders_order_change", args=[object_id],
                current_app=self.admin_site.name,
            )
            if request.GET:
                url += "?" + request.GET.urlencode()
            return redirect(url)


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    """Order lines, handy for support/debugging."""

    list_display = ("order", "product_title", "supplier_name", "quantity", "line_total", "shipping_share")
    search_fields = ("product_title", "supplier_name", "order__number")
    list_select_related = ("order",)
    readonly_fields = ORDER_ITEM_FIELDS + ("order", "product", "supplier", "created_at")

    def has_add_permission(self, request):
        return False


@admin.register(Shipment)
class ShipmentAdmin(admin.ModelAdmin):
    """Shipments, one per (order, supplier) pair."""

    list_display = ("order", "supplier_name", "status", "is_cod", "tracking_code", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("order__number", "supplier_name", "tracking_code")
    list_select_related = ("order", "supplier")
    readonly_fields = ("order", "supplier", "supplier_name", "is_cod", "created_at", "updated_at")

    def has_add_permission(self, request):
        return False
