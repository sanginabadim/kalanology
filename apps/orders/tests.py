"""Phase 6 tests — orders and checkout.

The invariants pinned here:

* an order is a *historical snapshot* — it survives the deletion of the
  product, the supplier and even a later price change;
* checkout is one atomic transaction: validate → create → empty the cart,
  with rollback on any failure;
* no money value ever comes from the client, and every price is re-read
  from the Phase 4 services at placing time;
* an order is only ever visible to its owner, and only through its number.
"""

import os

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from apps.cart.models import CartItem
from apps.cart.services.cart import get_or_create_user_cart
from apps.catalog.models import Product
from apps.suppliers.models import Supplier, SupplierProduct

from apps.orders.services.payment import (
    LOCAL_MOCK_AUTHORITY_PREFIX,
    VerifyResult,
    _generate_authority,
    complete_local_mock_payment,
    start_payment,
    verify_payment,
)

from .forms import CheckoutForm
from .models import (
    Order,
    OrderItem,
    OrderStatus,
    PaymentAttempt,
    PaymentStatus,
    Shipment,
)
from .services.payment import PaymentServiceError
from .services.checkout import EMPTY_CART_MESSAGE, CheckoutError, place_order
from .services.numbering import build_order_number, placeholder_number

User = get_user_model()
def configure_payment_test_environment(test_case):
    """
    Configure a safe environment for payment tests.

    No real ZarinPal SDK request is allowed during these tests.
    """
    patcher = patch.dict(
        os.environ,
        {
            "ZARINPAL_CALLBACK_URL": (
                "https://example.test/payment/callback/"
            ),
            "ZARINPAL_SANDBOX": "true",
            "ZARINPAL_TEST_MODE": "true",
            "ZARINPAL_LOCAL_MOCK": "false",
        },
    )

    patcher.start()
    test_case.addCleanup(patcher.stop)

PRICE = Decimal("1000000")


class FakeRequest:
    def __init__(self, user):
        self.user = user
COST = Decimal("500000")
PHONE = "09123456789"
PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
PHONE_FA = PHONE.translate(PERSIAN_DIGITS)  # how the templates render numbers

RECIPIENT = {
    "full_name": "علی رضایی",
    "phone": PHONE,
    "province": "تهران",
    "city": "تهران",
    "address": "خیابان آزادی، کوچه ۲، پلاک ۵",
    "postal_code": "1234567890",
    "note": "زنگ دوم بزنید.",
}


def make_user(phone="09120000001", **kwargs):
    return User.objects.create_user(phone=phone, **kwargs)


def make_product(title="محصول سفارش", **kwargs):
    kwargs.setdefault("selling_price", PRICE)
    return Product.objects.create(title=title, **kwargs)


def make_supplier(name="تأمین‌کننده سفارش", **kwargs):
    kwargs.setdefault("shipping_cost", 0)
    return Supplier.objects.create(name=name, **kwargs)


def make_supply(product, supplier, **kwargs):
    defaults = {
        "supplier_cost": COST,
        "availability": SupplierProduct.Availability.AVAILABLE,
        "shipping_cost": 0,
    }
    defaults.update(kwargs)
    return SupplierProduct.objects.create(product=product, supplier=supplier, **defaults)


def make_purchasable(title="محصول سفارش", **product_kwargs):
    """A product, a supplier and an active available supply row."""
    product = make_product(title=title, **product_kwargs)
    supplier = make_supplier()
    supply = make_supply(product, supplier)
    return product, supplier, supply


def make_order(user, number=None, **kwargs):
    """Create an order (and one item) directly, bypassing checkout.

    Without an explicit ``number`` the real numbering service runs, mirroring
    what :func:`place_order` does inside its transaction.
    """
    defaults = dict(RECIPIENT, items_total=PRICE, total_price=PRICE, online_payable=PRICE)
    defaults.update(kwargs)
    order = Order.objects.create(
        user=user, number=number or placeholder_number(), **defaults
    )
    if number is None:
        order.number = build_order_number(order)
        order.save(update_fields=["number"])
    OrderItem.objects.create(
        order=order,
        product_title="محصول اسنپ‌شات",
        unit_price=PRICE,
        quantity=1,
        line_total=PRICE,
    )
    return order


def fill_cart(client, product, quantity=1):
    """Add ``product`` to the logged-in user's cart through the real view."""
    return client.post(
        reverse("cart:add"), {"product_id": product.id, "quantity": quantity}
    )


class OrderModelTest(TestCase):
    """Order: creation, defaults, constraints and FK behaviour."""

    def setUp(self):
        self.user = make_user()

    def test_order_defaults_to_pending_payment(self):
        order = make_order(self.user)
        self.assertEqual(order.status, OrderStatus.PENDING_PAYMENT)

    def test_status_choices_are_complete(self):
        expected = {
            "pending_payment", "paid", "processing", "shipped", "delivered", "canceled"
        }
        self.assertEqual({value for value, _ in OrderStatus.choices}, expected)

    def test_status_can_be_changed_by_admin(self):
        order = make_order(self.user)
        order.status = OrderStatus.PAID
        order.save(update_fields=["status", "updated_at"])
        order.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.PAID)

    def test_items_total_must_not_be_negative(self):
        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                make_order(self.user, items_total=Decimal("-1"))

    def test_total_price_may_differ_from_items_total(self):
        """No constraint forces equality: shipping/tax arrive in later phases."""
        order = make_order(
            self.user, items_total=PRICE, total_price=PRICE + Decimal("50000")
        )
        self.assertEqual(order.total_price, PRICE + Decimal("50000"))

    def test_order_string_is_the_number(self):
        order = make_order(self.user, number="ORD-20260916-00001")
        self.assertEqual(str(order), "سفارش ORD-20260916-00001")

    def test_order_user_is_protected(self):
        order = make_order(self.user)
        with transaction.atomic():
            with self.assertRaises(ProtectedError):
                self.user.delete()
        order.refresh_from_db()  # still there

    def test_order_number_is_unique(self):
        make_order(self.user, number="ORD-20260916-00001")
        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                make_order(
                    make_user(phone="09120000002"), number="ORD-20260916-00001"
                )


class OrderItemModelTest(TestCase):
    """OrderItem: snapshot persistence, money rules and FK behaviour."""

    def setUp(self):
        self.user = make_user()
        self.order = make_order(self.user)
        self.product, self.supplier, self.supply = make_purchasable()

    def test_item_snapshot_survives_product_deletion(self):
        item = self.order.items.first()
        item.product = self.product
        item.save()
        self.supply.delete()  # the supply row protects the product (Phase 3)
        self.product.delete()
        item.refresh_from_db()
        self.assertIsNone(item.product)
        self.assertEqual(item.product_title, "محصول اسنپ‌شات")  # snapshot intact

    def test_item_snapshot_survives_supplier_deletion(self):
        item = self.order.items.first()
        item.supplier = self.supplier
        item.save()
        self.supply.delete()  # the supply row protects the supplier (Phase 3)
        self.supplier.delete()
        item.refresh_from_db()
        self.assertIsNone(item.supplier)
        self.assertEqual(item.supplier_name, "")  # FK gone, snapshot text intact

    def test_item_line_total_must_match_price_times_quantity(self):
        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                OrderItem.objects.create(
                    order=self.order,
                    product_title="x",
                    unit_price=PRICE,
                    quantity=2,
                    line_total=PRICE,  # wrong: should be 2 × PRICE
                )

    def test_item_quantity_must_be_positive(self):
        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                OrderItem.objects.create(
                    order=self.order,
                    product_title="x",
                    unit_price=PRICE,
                    quantity=0,
                    line_total=Decimal("0"),
                )

    def test_item_purchase_price_may_be_unknown(self):
        item = OrderItem.objects.create(
            order=self.order,
            product_title="x",
            purchase_price=None,
            unit_price=PRICE,
            quantity=1,
            line_total=PRICE,
        )
        self.assertIsNone(item.purchase_price)

    def test_item_purchase_price_must_not_be_negative(self):
        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                OrderItem.objects.create(
                    order=self.order,
                    product_title="x",
                    purchase_price=Decimal("-1"),
                    unit_price=PRICE,
                    quantity=1,
                    line_total=PRICE,
                )

    def test_items_are_deleted_with_their_order(self):
        item_id = self.order.items.first().id
        self.order.delete()
        self.assertFalse(OrderItem.objects.filter(id=item_id).exists())


class OrderNumberingTest(TestCase):
    """``ORD-YYYYMMDD-00001``: format, uniqueness, persistence."""

    def test_number_format(self):
        order = make_order(make_user())
        self.assertRegex(order.number, r"^ORD-\d{8}-\d{5}$")

    def test_number_embeds_the_local_date_and_pk(self):
        order = make_order(make_user())

        expected = f"ORD-20260916-{order.pk:05d}"
        self.assertEqual(
            build_order_number(order, date=date(2026, 9, 16)),
            expected,
        )

        self.assertEqual(
            build_order_number(order, date=date(2026, 9, 17)),
            f"ORD-20260917-{order.pk:05d}",
        )

    def test_number_is_persisted_and_unique(self):
        order = make_order(make_user())
        stored = Order.objects.get(id=order.id).number
        self.assertEqual(stored, order.number)
        self.assertTrue(Order.objects.filter(number=stored).exists())

    def test_placeholder_is_never_a_valid_final_number(self):
        placeholder = placeholder_number()
        order = make_order(make_user())
        final = build_order_number(order, date=date(2026, 9, 16))
        self.assertNotEqual(placeholder, final)
        self.assertNotIn(placeholder, [order.number])

    def test_placeholder_starts_with_the_tmp_marker(self):
        self.assertTrue(placeholder_number().startswith("TMP-"))


class CheckoutFormTest(TestCase):
    """The checkout form validates recipient data with Persian messages."""

    def test_valid_form(self):
        form = CheckoutForm(data=RECIPIENT)
        self.assertTrue(form.is_valid(), form.errors)

    def test_postal_code_and_note_are_optional(self):
        data = dict(RECIPIENT, postal_code="", note="")
        form = CheckoutForm(data=data)
        self.assertTrue(form.is_valid(), form.errors)

    def test_empty_form_is_invalid(self):
        form = CheckoutForm(data={})
        self.assertFalse(form.is_valid())

    def test_invalid_phone_is_rejected(self):
        form = CheckoutForm(data=dict(RECIPIENT, phone="12345"))
        self.assertFalse(form.is_valid())
        self.assertIn("phone", form.errors)

    def test_persian_digits_in_phone_are_normalized(self):
        form = CheckoutForm(data=dict(RECIPIENT, phone="۰۹۱۲۳۴۵۶۷۸۹"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["phone"], "09123456789")

    def test_non_numeric_postal_code_is_rejected(self):
        form = CheckoutForm(data=dict(RECIPIENT, postal_code="abcde"))
        self.assertFalse(form.is_valid())
        self.assertIn("postal_code", form.errors)


class CheckoutFlowTest(TestCase):
    """The real checkout: view → place_order → order, snapshot, empty cart."""

    def setUp(self):
        # PHONE as the account phone, so the fallback prefill can be asserted.
        self.user = make_user(phone=PHONE)
        self.client.force_login(self.user)
        self.product, self.supplier, self.supply = make_purchasable()
        self.checkout_url = reverse("orders:checkout")

    # --- access ------------------------------------------------------------
    def test_anonymous_user_is_redirected_to_login(self):
        response = Client().get(self.checkout_url)
        self.assertRedirects(response, f"/accounts/login/?next={self.checkout_url}")

    # --- GET ----------------------------------------------------------------
    def test_get_shows_the_form_and_the_summary(self):
        fill_cart(self.client, self.product)
        response = self.client.get(self.checkout_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ثبت سفارش")
        self.assertContains(response, self.product.title)

    def test_get_with_an_empty_cart_redirects_back(self):
        response = self.client.get(self.checkout_url, follow=True)
        self.assertRedirects(response, reverse("cart:detail"))
        self.assertContains(response, EMPTY_CART_MESSAGE)
    def test_get_with_an_unavailable_item_redirects_back(self):
        fill_cart(self.client, self.product)
        self.supply.is_active = False
        self.supply.save()
        response = self.client.get(self.checkout_url, follow=True)
        self.assertRedirects(response, reverse("cart:detail"))
        self.assertContains(response, "قابل خرید نیستند")

    def test_get_never_creates_an_order(self):
        fill_cart(self.client, self.product)
        self.client.get(self.checkout_url)
        self.assertEqual(Order.objects.count(), 0)

    def test_form_is_prefilled_from_the_last_order(self):
        fill_cart(self.client, self.product)  # the form only shows for a filled cart
        make_order(self.user)
        response = self.client.get(self.checkout_url)
        self.assertContains(response, 'value="علی رضایی"')

    def test_form_falls_back_to_the_user_phone(self):
        fill_cart(self.client, self.product)
        response = self.client.get(self.checkout_url)
        self.assertContains(response, f'value="{PHONE}"')

    # --- POST: success ------------------------------------------------------
    def test_valid_post_places_the_order(self):
        fill_cart(self.client, self.product, quantity=2)
        response = self.client.post(self.checkout_url, RECIPIENT)
        order = Order.objects.get()
        self.assertRedirects(
            response, reverse("orders:detail", kwargs={"number": order.number})
        )
        self.assertEqual(order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(order.user, self.user)

    def test_success_message_contains_the_number(self):
        fill_cart(self.client, self.product)
        response = self.client.post(self.checkout_url, RECIPIENT, follow=True)
        self.assertContains(response, "ثبت شد")
        self.assertContains(response, Order.objects.get().number)

    def test_totals_are_calculated_server_side(self):
        fill_cart(self.client, self.product, quantity=3)
        self.client.post(self.checkout_url, RECIPIENT)
        order = Order.objects.get()
        self.assertEqual(order.items_total, PRICE * 3)
        self.assertEqual(order.total_price, order.items_total)

    def test_cart_is_emptied_after_a_successful_order(self):
        fill_cart(self.client, self.product)
        self.client.post(self.checkout_url, RECIPIENT)
        self.assertFalse(self.user.cart.items.exists())

    def test_reposting_the_form_does_not_create_a_second_order(self):
        fill_cart(self.client, self.product)
        self.client.post(self.checkout_url, RECIPIENT)
        response = self.client.post(self.checkout_url, RECIPIENT, follow=True)
        self.assertEqual(Order.objects.count(), 1)
        self.assertContains(response, EMPTY_CART_MESSAGE)

    def test_invalid_form_creates_no_order(self):
        fill_cart(self.client, self.product)
        response = self.client.post(self.checkout_url, {"full_name": ""})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Order.objects.count(), 0)
        self.assertContains(response, "این فیلد لازم است")


    # --- POST: refusal ------------------------------------------------------
    def _refuse_checkout_and_assert_no_order(self):
        response = self.client.post(self.checkout_url, RECIPIENT, follow=True)
        self.assertRedirects(response, reverse("cart:detail"))
        self.assertFalse(Order.objects.exists())
        self.assertTrue(self.user.cart.items.exists())  # cart untouched
        return response

    def test_an_inactive_product_refuses_the_order(self):
        fill_cart(self.client, self.product)
        self.product.is_active = False
        self.product.save()
        response = self._refuse_checkout_and_assert_no_order()
        self.assertContains(response, self.product.title)

    def test_an_inactive_supplier_refuses_the_order(self):
        fill_cart(self.client, self.product)
        self.supplier.is_active = False
        self.supplier.save()
        self._refuse_checkout_and_assert_no_order()

    def test_an_out_of_stock_supply_refuses_the_order(self):
        fill_cart(self.client, self.product)
        self.supply.availability = SupplierProduct.Availability.OUT_OF_STOCK
        self.supply.save()
        self._refuse_checkout_and_assert_no_order()

    def test_a_deactivated_supply_row_refuses_the_order(self):
        fill_cart(self.client, self.product)
        self.supply.is_active = False
        self.supply.save()
        response = self._refuse_checkout_and_assert_no_order()
        self.assertContains(response, self.product.title)

    def test_empty_cart_post_refuses_the_order(self):
        response = self.client.post(self.checkout_url, RECIPIENT, follow=True)
        self.assertRedirects(response, reverse("cart:detail"))
        self.assertEqual(Order.objects.count(), 0)
        self.assertContains(response, EMPTY_CART_MESSAGE)

    def test_unavailable_message_lists_the_offending_titles(self):
        other, _, other_supply = make_purchasable(title="محصول دوم سفارش")
        fill_cart(self.client, self.product)
        fill_cart(self.client, other)
        self.supply.availability = SupplierProduct.Availability.OUT_OF_STOCK
        self.supply.save()
        response = self.client.post(self.checkout_url, RECIPIENT, follow=True)
        # The refusal message (not the cart page, which lists every row) must
        # name only the offending products.
        messages_text = " ".join(str(m) for m in get_messages(response.wsgi_request))
        self.assertIn(self.product.title, messages_text)
        self.assertNotIn(other.title, messages_text)
        self.assertFalse(Order.objects.exists())

    # --- pricing ------------------------------------------------------------
    def test_client_price_is_never_trusted(self):
        fill_cart(self.client, self.product, quantity=2)
        self.client.post(self.checkout_url, dict(RECIPIENT, price="1", total="1"))
        order = Order.objects.get()
        self.assertEqual(order.total_price, PRICE * 2)

    def test_a_price_change_between_add_and_checkout_is_honoured(self):
        fill_cart(self.client, self.product)
        self.product.discount_price = PRICE - Decimal("100000")
        self.product.save()
        self.client.post(self.checkout_url, RECIPIENT)
        order = Order.objects.get()
        self.assertEqual(order.total_price, PRICE - Decimal("100000"))

    def test_snapshot_stores_the_full_purchase_snapshot(self):
        fill_cart(self.client, self.product, quantity=2)
        self.client.post(self.checkout_url, RECIPIENT)
        item = OrderItem.objects.get()
        self.assertEqual(item.purchase_price, COST)
        self.assertEqual(item.supplier, self.supplier)
        self.assertEqual(item.supplier_name, self.supplier.name)
        self.assertEqual(item.product_title, self.product.title)
        self.assertEqual(item.product_slug, self.product.slug)
        self.assertEqual(item.unit_price, PRICE)
        self.assertEqual(item.quantity, 2)
        self.assertEqual(item.line_total, PRICE * 2)

    def test_snapshot_stores_the_supplier_external_id(self):
        self.supply.external_id = "SUP-99887"
        self.supply.save(update_fields=["external_id"])
        fill_cart(self.client, self.product, quantity=2)
        self.client.post(self.checkout_url, RECIPIENT)
        item = OrderItem.objects.get()
        self.assertEqual(item.supplier_external_id, "SUP-99887")

    def test_external_id_snapshot_survives_later_supply_changes(self):
        self.supply.external_id = "SUP-99887"
        self.supply.save(update_fields=["external_id"])
        fill_cart(self.client, self.product)
        self.client.post(self.checkout_url, RECIPIENT)
        item = OrderItem.objects.get()
        # the supply row mutates and then disappears — the order remembers
        self.supply.external_id = "CHANGED-LATER"
        self.supply.save(update_fields=["external_id"])
        self.supply.delete()
        item.refresh_from_db()
        self.assertEqual(item.supplier_external_id, "SUP-99887")
        self.assertEqual(item.supplier_name, self.supplier.name)

    def test_checkout_lock_tolerates_a_user_without_a_cart_row(self):
        # the select_for_update() lookup finds no cart row — checkout must
        # behave exactly like before: refused with the empty-cart message.
        response = self.client.post(self.checkout_url, RECIPIENT, follow=True)
        self.assertRedirects(response, reverse("cart:detail"))
        self.assertContains(response, EMPTY_CART_MESSAGE)
        self.assertEqual(Order.objects.count(), 0)

    # --- CSRF ---------------------------------------------------------------
    def test_post_without_csrf_token_is_rejected(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        fill_cart(strict, self.product)
        response = strict.post(self.checkout_url, RECIPIENT)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Order.objects.exists())

    def test_get_never_mutates_the_cart(self):
        fill_cart(self.client, self.product)
        self.client.get(self.checkout_url)
        self.assertTrue(self.user.cart.items.exists())


class OrderPagesTest(TestCase):
    """``/orders/`` and ``/orders/<number>/``: access, snapshot, UI."""

    def setUp(self):
        self.user = make_user()
        self.other = make_user(phone="09120000002")
        self.client.force_login(self.user)
        self.order = make_order(self.user, number="ORD-20260916-00001")
        self.list_url = reverse("orders:order_list")
        self.detail_url = reverse(
            "orders:detail", kwargs={"number": self.order.number}
        )

    def test_anonymous_user_is_redirected_to_login(self):
        self.assertRedirects(
            Client().get(self.list_url), f"/accounts/login/?next={self.list_url}"
        )
        self.assertRedirects(
            Client().get(self.detail_url), f"/accounts/login/?next={self.detail_url}"
        )

    def test_list_shows_only_the_user_s_own_orders(self):
        other_order = make_order(self.other)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.order.number)
        self.assertNotContains(response, other_order.number)

    def test_list_orders_are_newest_first(self):
        older = make_order(self.user, number="ORD-20260915-00002")
        newer = make_order(self.user, number="ORD-20260917-00003")
        content = self.client.get(self.list_url).content.decode()
        self.assertLess(content.index(newer.number), content.index(older.number))

    def test_list_is_paginated_like_the_catalog(self):
        # A distinct date keeps the numbers clear of the setUp order's number.
        for i in range(13):
            make_order(self.user, number=f"ORD-20260910-{i:05d}")
        self.assertEqual(self.client.get(f"{self.list_url}?page=2").status_code, 200)

    def test_detail_shows_the_full_snapshot(self):
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        for fragment in (
            self.order.number,
            self.order.full_name,
            PHONE_FA,  # the UI renders numbers with Persian digits
            self.order.province,
            self.order.city,
            self.order.address,
            "محصول اسنپ‌شات",
            "در انتظار پرداخت",
        ):
            self.assertContains(response, fragment)

    def test_unknown_number_is_not_found(self):
        response = self.client.get(reverse("orders:detail", kwargs={"number": "ORD-00000000-99999"}))
        self.assertEqual(response.status_code, 404)

    def test_another_user_s_order_is_not_found(self):
        make_order(self.other, number="ORD-20260916-00042")
        response = self.client.get(
            reverse("orders:detail", kwargs={"number": "ORD-20260916-00042"})
        )
        self.assertEqual(response.status_code, 404)

    def test_detail_survives_product_and_supplier_deletion(self):
        product, supplier, supply = make_purchasable(title="محصول قابل حذف")
        # the snapshot texts are the ones captured at purchase time
        self.order.items.update(
            product=product,
            supplier=supplier,
            product_title=product.title,
            product_slug=product.slug,
        )
        supply.delete()  # the supply row protects both product and supplier
        product.delete()
        supplier.delete()
        self.order.refresh_from_db()
        item = self.order.items.get()
        self.assertIsNone(item.product)
        self.assertIsNone(item.supplier)
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "محصول قابل حذف")

    def test_detail_uses_a_bounded_number_of_queries(self):
        # session + user, order (+user join), items (+product join) and the
        # navbar cart badge — five queries, however many items the order has.
        with self.assertNumQueries(5):
            self.client.get(self.detail_url)


# === CONTINUE ===


class ShippingCheckoutTest(TestCase):
    """Phase 6 shipping: online vs COD checkout flows."""

    def setUp(self):
        self.user = make_user(phone=PHONE)
        self.client.force_login(self.user)
        self.product, self.supplier, self.supply = make_purchasable()
        self.checkout_url = reverse("orders:checkout")

    def _fill(self):
        fill_cart(self.client, self.product)

    def test_online_shipping_single_supplier(self):
        self._fill()
        self.supplier.shipping_cost = 5000
        self.supplier.shipping_is_cod = False
        self.supplier.save()
        self.supply.shipping_cost = 5000
        self.supply.save()

        response = self.client.post(
            self.checkout_url,
            dict(RECIPIENT, **{f"shipping_method_{self.supplier.pk}": "online"}),
        )
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get()
        self.assertEqual(order.shipping_online_total, 5000)
        self.assertEqual(order.shipping_cod_total, 0)
        self.assertEqual(order.cod_due, 0)
        self.assertEqual(order.shipping_total, 5000)
        self.assertEqual(order.order_total, PRICE + 5000)
        self.assertEqual(order.online_payable, PRICE + 5000)
        self.assertEqual(order.total_price, PRICE)
        self.assertEqual(order.items_total, PRICE)

    def test_cod_shipping_single_supplier(self):
        self._fill()
        self.supplier.shipping_cost = 5000
        self.supplier.shipping_is_cod = True
        self.supplier.save()
        self.supply.shipping_cost = 5000
        self.supply.shipping_is_cod = True
        self.supply.save()

        response = self.client.post(
            self.checkout_url,
            dict(RECIPIENT, **{f"shipping_method_{self.supplier.pk}": "cod"}),
        )
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get()
        self.assertEqual(order.shipping_online_total, 0)
        self.assertEqual(order.shipping_cod_total, 5000)
        self.assertEqual(order.cod_due, 5000)
        self.assertEqual(order.shipping_total, 5000)
        self.assertEqual(order.order_total, PRICE + 5000)
        self.assertEqual(order.online_payable, PRICE)
        self.assertEqual(order.total_price, PRICE)
        shipment = Shipment.objects.get(order=order)
        self.assertTrue(shipment.is_cod)

    def test_cod_rejected_for_non_cod_supplier(self):
        self._fill()
        self.supplier.shipping_cost = 5000
        self.supplier.shipping_is_cod = False
        self.supplier.save()
        self.supply.shipping_cost = 5000
        self.supply.save()

        response = self.client.post(
            self.checkout_url,
            dict(RECIPIENT, **{f"shipping_method_{self.supplier.pk}": "cod"}),
            follow=True,
        )
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(Shipment.objects.count(), 0)

    def test_zero_shipping_cost_valid(self):
        self._fill()
        self.supplier.shipping_cost = 0
        self.supplier.save()
        self.supply.shipping_cost = 0
        self.supply.save()

        response = self.client.post(self.checkout_url, RECIPIENT)
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get()
        self.assertEqual(order.shipping_total, 0)
        self.assertEqual(order.online_payable, PRICE)

    def test_none_shipping_cost_rejected(self):
        self._fill()
        self.supplier.shipping_cost = None
        self.supplier.save()
        self.supply.shipping_cost = None
        self.supply.save()

        response = self.client.post(self.checkout_url, RECIPIENT, follow=True)
        self.assertEqual(Order.objects.count(), 0)

    def test_single_charge_per_supplier(self):
        self._fill()
        fill_cart(self.client, self.product)
        self.supplier.shipping_cost = 5000
        self.supplier.save()
        self.supply.shipping_cost = 5000
        self.supply.save()

        response = self.client.post(self.checkout_url, RECIPIENT)
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get()
        self.assertEqual(order.shipping_total, 5000)


class ShippingPricingTest(TestCase):
    def test_resolve_shipping_cost_zero_vs_none(self):
        from apps.orders.services.pricing import resolve_shipping_cost

        supplier = make_supplier(shipping_cost=0)
        sp = make_supply(make_product(), supplier, shipping_cost=0)
        self.assertEqual(resolve_shipping_cost(supplier, sp), 0)

        supplier2 = make_supplier(shipping_cost=None)
        sp2 = make_supply(make_product(), supplier2, shipping_cost=None)
        self.assertIsNone(resolve_shipping_cost(supplier2, sp2))

        sp3 = make_supply(make_product(), supplier, shipping_cost=5000)
        self.assertEqual(resolve_shipping_cost(supplier, sp3), 5000)

    def test_calculate_allocations_single(self):
        from apps.orders.services.pricing import calculate_shipping_allocations

        supplier = make_supplier(shipping_cost=5000)
        sp = make_supply(make_product(), supplier, shipping_cost=5000)
        lines = [
            {"supplier_id": supplier.pk, "supplier": supplier, "supplier_product": sp, "quantity": 2, "is_free_shipping": False},
        ]
        result = calculate_shipping_allocations(lines)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["shipping_cost"], 5000)
        self.assertEqual(result[0]["allocations"], [5000])

    def test_is_cod(self):
        from apps.orders.services.pricing import is_cod

        s = make_supplier(shipping_is_cod=True)
        self.assertTrue(is_cod(s))
        self.assertFalse(is_cod(None))

class ShippingMultiSupplierTest(TestCase):
    """Multi-supplier checkout with mixed online/COD shipping."""

    def setUp(self):
        self.user = make_user(phone=PHONE)
        self.client.force_login(self.user)
        self.product1, self.supplier1, self.supply1 = make_purchasable(title="محصول اول")
        self.product2, self.supplier2, self.supply2 = make_purchasable(title="محصول دوم")
        self.checkout_url = reverse("orders:checkout")

    def test_multi_supplier_mixed_shipping(self):
        fill_cart(self.client, self.product1)
        fill_cart(self.client, self.product2)

        self.supplier1.shipping_cost = 3000
        self.supplier1.shipping_is_cod = False
        self.supplier1.save()
        self.supply1.shipping_cost = 3000
        self.supply1.save()

        self.supplier2.shipping_cost = 7000
        self.supplier2.shipping_is_cod = True
        self.supplier2.save()
        self.supply2.shipping_cost = 7000
        self.supply2.shipping_is_cod = True
        self.supply2.save()

        response = self.client.post(
            self.checkout_url,
            dict(
                RECIPIENT,
                **{
                    f"shipping_method_{self.supplier1.pk}": "online",
                    f"shipping_method_{self.supplier2.pk}": "cod",
                },
            ),
        )
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get()
        self.assertEqual(order.shipping_online_total, 3000)
        self.assertEqual(order.shipping_cod_total, 7000)
        self.assertEqual(order.cod_due, 7000)
        self.assertEqual(order.shipping_total, 10000)
        self.assertEqual(order.online_payable, PRICE * 2 + 3000)
        self.assertEqual(order.order_total, PRICE * 2 + 10000)
        self.assertEqual(order.total_price, PRICE * 2)
        self.assertEqual(order.items_total, PRICE * 2)

        s1 = Shipment.objects.get(order=order, supplier=self.supplier1)
        s2 = Shipment.objects.get(order=order, supplier=self.supplier2)
        self.assertFalse(s1.is_cod)


class VerifyServiceTest(TestCase):
    """Payment service tests — deterministic fake gateway responses."""

    def setUp(self):
        configure_payment_test_environment(self)

        self.user = make_user()
        self.order = make_order(self.user, number="ORD-TEST-0001")

    def _fake_request(self, method, path, data=None):
        return {
            "code": 100, "message": "OK",
            "data": {"authority": _generate_authority(), "ref_id": "ref-0001"},
        }

    def test_successful_request_creates_started_attempt(self):
        with patch("apps.orders.services.payment._zarinpal_api", side_effect=self._fake_request):
            result = start_payment(self.order, self.user)
        self.assertIn("authority", result)
        self.assertEqual(self.order.payment_attempts.count(), 1)
        self.assertEqual(self.order.payment_attempts.first().status, PaymentStatus.STARTED)
        self.assertEqual(self.order.payment_attempts.first().amount, self.order.online_payable)

    def test_authority_assigned_once(self):
        with patch("apps.orders.services.payment._zarinpal_api", side_effect=self._fake_request):
            start_payment(self.order, self.user)
            attempt = self.order.payment_attempts.first()
        first_authority = attempt.authority
        self.assertIsNotNone(first_authority)
        # Second start_payment should fail because an unresolved attempt exists.
        with patch("apps.orders.services.payment._zarinpal_api", side_effect=self._fake_request):
            with self.assertRaises(PaymentServiceError):
                start_payment(self.order, self.user)
            attempt.refresh_from_db()
        self.assertEqual(attempt.authority, first_authority)

    def test_order_not_pending_payment_rejected(self):
        self.order.status = OrderStatus.PAID
        self.order.save()
        with patch("apps.orders.services.payment._zarinpal_api") as mock:
            mock.side_effect = RuntimeError("no mock")
            with self.assertRaises(PaymentServiceError):
                start_payment(self.order, self.user)
        self.assertEqual(self.order.payment_attempts.count(), 0)

    def test_amount_validated_before_gateway_call(self):
        self.order.online_payable = Decimal("0")
        self.order.save()
        with patch("apps.orders.services.payment._zarinpal_api") as mock:
            with self.assertRaises(PaymentServiceError):
                start_payment(self.order, self.user)
        mock.assert_not_called()

    def test_positive_amount_accepted(self):
        with patch("apps.orders.services.payment._zarinpal_api", side_effect=self._fake_request):
            result = start_payment(self.order, self.user)
        self.assertEqual(result["authority"], self.order.payment_attempts.first().authority)


    def test_authority_not_assigned_during_started_to_verifying(self):
        with patch("apps.orders.services.payment._zarinpal_api", side_effect=self._fake_request):
            start_payment(self.order, self.user)
            attempt = self.order.payment_attempts.first()
        self.assertIsNotNone(attempt.authority)

    def test_gateway_exception_does_not_leak_raw_error(self):
        secret_message = "SECRET-EXCEPTION-CONTENT"

        with self.assertLogs(
            "apps.orders.services.payment", level="ERROR"
        ) as captured:
            with patch(
                "apps.orders.services.payment._zarinpal_api",
                side_effect=RuntimeError(secret_message),
            ):
                with self.assertRaises(PaymentServiceError) as raised:
                    start_payment(self.order, self.user)

        self.assertEqual(
            str(raised.exception),
            "Payment request could not be confirmed. Please contact support.",
        )
        self.assertNotIn(secret_message, str(raised.exception))

        logged_output = "\\n".join(captured.output)
        self.assertIn("RuntimeError", logged_output)
        self.assertNotIn(secret_message, logged_output)

        attempt = self.order.payment_attempts.first()
        self.assertIsNotNone(attempt)
        self.assertEqual(attempt.status, PaymentStatus.AMBIGUOUS)

    def test_network_failure_marks_ambiguous(self):
        with patch("apps.orders.services.payment._zarinpal_api") as mock:
            mock.side_effect = ConnectionError("network down")
            with self.assertRaises(PaymentServiceError):
                start_payment(self.order, self.user)
        attempt = self.order.payment_attempts.first()
        self.assertEqual(attempt.status, PaymentStatus.AMBIGUOUS)

    def test_gateway_5xx_marks_ambiguous(self):
        with patch("apps.orders.services.payment._zarinpal_api") as mock:
            mock.side_effect = RuntimeError("HTTP 500")
            with self.assertRaises(PaymentServiceError):
                start_payment(self.order, self.user)
        attempt = self.order.payment_attempts.first()
        self.assertEqual(attempt.status, PaymentStatus.AMBIGUOUS)

    def _create_started_attempt(self):
        with patch(
            "apps.orders.services.payment._zarinpal_api",
            side_effect=self._fake_request,
        ):
            start_payment(self.order, self.user)

        return self.order.payment_attempts.get()

    def test_verify_code_100_marks_attempt_and_order_paid(self):
        attempt = self._create_started_attempt()

        with patch(
            "apps.orders.services.payment._zarinpal_api"
        ) as mock:
            mock.return_value = {"data": {"code": 100, "ref_id": "verify-100"}}

            result = verify_payment(self.order, attempt.authority)

        attempt.refresh_from_db()
        self.order.refresh_from_db()

        self.assertEqual(result.code, "verified")
        self.assertEqual(result.attempt.status, PaymentStatus.VERIFIED)
        self.assertEqual(attempt.status, PaymentStatus.VERIFIED)
        self.assertEqual(attempt.ref_id, "verify-100")
        self.assertEqual(self.order.status, OrderStatus.PAID)
        self.assertEqual(self.order.version, 2)

        mock.assert_called_once_with(
            "POST",
            "/pg/v4/payment/verify.json",
            data={
                "authority": attempt.authority,
                "amount": int(attempt.amount),
            },
        )

    def _assert_incomplete_verify_response_is_ambiguous(self, response):
        attempt = self._create_started_attempt()

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            return_value=response,
        ):
            result = verify_payment(self.order, attempt.authority)

        attempt.refresh_from_db()
        self.order.refresh_from_db()

        self.assertEqual(result.code, "review_required")
        self.assertEqual(attempt.status, PaymentStatus.AMBIGUOUS)
        self.assertEqual(attempt.ref_id, "")
        self.assertIsNone(attempt.verified_at)
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(self.order.version, 1)

    def test_verify_code_100_without_data_is_ambiguous(self):
        self._assert_incomplete_verify_response_is_ambiguous(
            {"code": 100}
        )

    def test_verify_code_100_with_empty_data_is_ambiguous(self):
        self._assert_incomplete_verify_response_is_ambiguous(
            {"data": {}}
        )

    def test_verify_code_100_without_ref_id_is_ambiguous(self):
        self._assert_incomplete_verify_response_is_ambiguous(
            {"data": {"code": 100}}
        )

    def test_verify_code_100_with_invalid_ref_id_is_ambiguous(self):
        self._assert_incomplete_verify_response_is_ambiguous(
            {"data": {"code": 100, "ref_id": {}}}
        )

    def test_verify_uses_payment_attempt_amount_snapshot(self):
        attempt = self._create_started_attempt()

        snapshot_amount = Decimal("950000")
        PaymentAttempt.objects.filter(pk=attempt.pk).update(
            amount=snapshot_amount
        )
        attempt.refresh_from_db()

        with patch(
            "apps.orders.services.payment._zarinpal_api"
        ) as mock:
            mock.return_value = {"data": {"code": 100, "ref_id": "snapshot-100"}}

            result = verify_payment(self.order, attempt.authority)

        self.assertEqual(result.code, "verified")
        mock.assert_called_once_with(
            "POST",
            "/pg/v4/payment/verify.json",
            data={
                "authority": attempt.authority,
                "amount": 950000,
            },
        )

    def test_verify_network_failure_marks_attempt_ambiguous(self):
        attempt = self._create_started_attempt()

        with patch(
            "apps.orders.services.payment._zarinpal_api"
        ) as mock:
            mock.side_effect = ConnectionError("network unavailable")

            result = verify_payment(self.order, attempt.authority)

        attempt.refresh_from_db()

        self.assertEqual(result.code, "review_required")
        self.assertEqual(attempt.status, PaymentStatus.AMBIGUOUS)
        mock.assert_called_once()

    def test_verify_network_race_requires_order_paid_before_already_verified(self):
        attempt = self._create_started_attempt()

        def fake_verify(method, path, data=None):
            PaymentAttempt.objects.filter(pk=attempt.pk).update(
                status=PaymentStatus.VERIFIED
            )
            raise ConnectionError("private-network-error")

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            side_effect=fake_verify,
        ):
            result = verify_payment(self.order, attempt.authority)

        attempt.refresh_from_db()
        self.order.refresh_from_db()

        self.assertEqual(result.code, VerifyResult.REVIEW_REQUIRED)
        self.assertEqual(attempt.status, PaymentStatus.VERIFIED)
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertNotIn("private-network-error", result.message)
        self.assertNotIn(attempt.authority, result.message)

    def test_verify_unknown_response_race_requires_order_paid(self):
        attempt = self._create_started_attempt()

        def fake_verify(method, path, data=None):
            PaymentAttempt.objects.filter(pk=attempt.pk).update(
                status=PaymentStatus.VERIFIED
            )
            return {"code": 999, "data": {}}

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            side_effect=fake_verify,
        ):
            result = verify_payment(self.order, attempt.authority)

        attempt.refresh_from_db()
        self.order.refresh_from_db()

        self.assertEqual(result.code, VerifyResult.REVIEW_REQUIRED)
        self.assertEqual(attempt.status, PaymentStatus.VERIFIED)
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)

    def test_verify_boolean_code_is_not_accepted(self):
        attempt = self._create_started_attempt()

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            return_value={"code": True, "data": {}},
        ):
            result = verify_payment(self.order, attempt.authority)

        attempt.refresh_from_db()

        self.assertEqual(result.code, VerifyResult.REVIEW_REQUIRED)
        self.assertEqual(attempt.status, PaymentStatus.AMBIGUOUS)

    def test_verify_unknown_response_marks_attempt_ambiguous(self):
        attempt = self._create_started_attempt()

        with patch(
            "apps.orders.services.payment._zarinpal_api"
        ) as mock:
            mock.return_value = {
                "code": 999,
                "message": "Unknown response",
                "data": {},
            }

            result = verify_payment(self.order, attempt.authority)

        attempt.refresh_from_db()

        self.assertEqual(result.code, "review_required")
        self.assertEqual(attempt.status, PaymentStatus.AMBIGUOUS)
        mock.assert_called_once()

    def test_verify_code_101_marks_verifying_attempt_ambiguous(self):
        attempt = self._create_started_attempt()

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            return_value={"data": {"code": 101}},
        ) as mock:
            result = verify_payment(self.order, attempt.authority)

        attempt.refresh_from_db()
        self.order.refresh_from_db()

        self.assertEqual(result.code, VerifyResult.REVIEW_REQUIRED)
        self.assertEqual(attempt.status, PaymentStatus.AMBIGUOUS)
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(self.order.version, 1)
        mock.assert_called_once()

    def test_verify_code_101_requires_verified_attempt_and_paid_order(self):
        attempt = self._create_started_attempt()

        def fake_verify(method, path, data=None):
            PaymentAttempt.objects.filter(pk=attempt.pk).update(
                status=PaymentStatus.VERIFIED
            )
            Order.objects.filter(pk=self.order.pk).update(
                status=OrderStatus.PAID
            )
            return {"data": {"code": 101}}

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            side_effect=fake_verify,
        ) as mock:
            result = verify_payment(self.order, attempt.authority)

        self.assertEqual(result.code, "already_verified")
        self.assertEqual(result.attempt.status, PaymentStatus.VERIFIED)
        mock.assert_called_once()

    def test_verify_does_not_repeat_request_for_verified_attempt(self):
        attempt = self._create_started_attempt()

        with patch(
            "apps.orders.services.payment._zarinpal_api"
        ) as mock:
            mock.return_value = {"data": {"code": 100, "ref_id": "verify-once"}}

            first_result = verify_payment(self.order, attempt.authority)
            second_result = verify_payment(self.order, attempt.authority)

        self.assertEqual(first_result.code, "verified")
        self.assertEqual(second_result.code, "review_required")
        mock.assert_called_once()

    def test_local_mock_authority_never_calls_gateway(self):
        attempt = self._create_started_attempt()

        local_authority = f"{LOCAL_MOCK_AUTHORITY_PREFIX}test-authority"
        PaymentAttempt.objects.filter(pk=attempt.pk).update(
            authority=local_authority
        )

        with patch(
            "apps.orders.services.payment._zarinpal_api"
        ) as mock:
            result = verify_payment(self.order, local_authority)

        self.assertEqual(result.code, "review_required")
        mock.assert_not_called()


class PaymentConcurrencyTest(TransactionTestCase):
    """Real PostgreSQL concurrency tests using independent thread connections."""

    def setUp(self):
        configure_payment_test_environment(self)
        self.user = make_user()
        self.order = make_order(
            self.user,
            number="ORD-TEST-CONCURRENCY-0001",
        )

    def _start_payment(self):
        with patch("apps.orders.services.payment._zarinpal_api") as mock:
            mock.return_value = {
                "code": 100,
                "data": {"authority": _generate_authority()},
            }
            return start_payment(self.order, self.user)

    def test_two_simultaneous_start_payment_requests(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import close_old_connections

        barrier = Barrier(2)

        def fake_request(method, path, data=None):
            return {
                "code": 100,
                "data": {"authority": _generate_authority()},
            }

        def worker():
            close_old_connections()
            try:
                user = User.objects.get(pk=self.user.pk)
                order = Order.objects.get(pk=self.order.pk)
                barrier.wait(timeout=10)

                try:
                    start_payment(order, user)
                    return "started"
                except PaymentServiceError:
                    return "rejected"
            finally:
                close_old_connections()

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            side_effect=fake_request,
        ) as gateway_mock:
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(worker) for _ in range(2)]
                results = [future.result(timeout=20) for future in futures]

        self.assertCountEqual(results, ["started", "rejected"])
        self.assertEqual(gateway_mock.call_count, 1)
        self.assertEqual(self.order.payment_attempts.count(), 1)

    def test_duplicate_callbacks_do_not_create_duplicate_verify(self):
        self._start_payment()
        authority = self.order.payment_attempts.first().authority

        with patch("apps.orders.services.payment._zarinpal_api") as mock:
            mock.return_value = {
                "data": {"status": "VERIFIED", "ref_id": "ref-dup"},
            }
            self.client.get(
                reverse("orders:payment_callback"),
                {"Status": "OK", "Authority": authority},
            )
            self.client.get(
                reverse("orders:payment_callback"),
                {"Status": "OK", "Authority": authority},
            )

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PAID)
        self.assertEqual(self.order.payment_attempts.count(), 1)

    def test_concurrent_callbacks_only_one_verifies(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier, Event
        from django.db import close_old_connections
        from django.test import Client

        self._start_payment()
        attempt = self.order.payment_attempts.get()
        authority = attempt.authority

        barrier = Barrier(2)

        def fake_request(method, path, data=None):
            # Both callbacks complete Inquiry before either finalizes.
            barrier.wait(timeout=10)
            return {
                "data": {"status": "VERIFIED", "ref_id": "ref-concurrent"},
            }

        def worker():
            close_old_connections()
            try:
                response = Client().get(
                    reverse("orders:payment_callback"),
                    {"Status": "OK", "Authority": authority},
                )
                return response.status_code
            finally:
                close_old_connections()

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            side_effect=fake_request,
        ) as gateway_mock:
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(worker) for _ in range(2)]
                statuses = [future.result(timeout=25) for future in futures]

        self.assertEqual(statuses, [302, 302])
        self.assertEqual(gateway_mock.call_count, 2)

        attempt.refresh_from_db()
        self.order.refresh_from_db()

        self.assertEqual(attempt.status, PaymentStatus.VERIFIED)
        self.assertEqual(self.order.status, OrderStatus.PAID)
        self.assertEqual(self.order.version, 2)
        self.assertEqual(self.order.payment_attempts.count(), 1)
class PaymentCallbackViewTest(TestCase):
    """Payment callback view tests."""

    def setUp(self):
        configure_payment_test_environment(self)

        self.user = make_user()
        self.order = make_order(self.user, number="ORD-TEST-CALLBACK-0001")

    def _start_payment(self):
        with patch("apps.orders.services.payment._zarinpal_api") as mock:
            mock.return_value = {"code": 100, "data": {"authority": _generate_authority()}}
            return start_payment(self.order, self.user)

    def test_valid_callback_with_status_ok(self):
        self._start_payment()
        authority = self.order.payment_attempts.first().authority
        with patch("apps.orders.services.payment._zarinpal_api") as mock:
            mock.return_value = {"data": {"status": "VERIFIED", "ref_id": "ref-12345"}}
            response = self.client.get(reverse("orders:payment_callback"), {"Status": "OK", "Authority": authority})
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PAID)

    def test_inquiry_paid_runs_verify_and_finalizes_on_code_100(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            side_effect=[
                {"data": {"status": "PAID"}},
                {"data": {"code": 100, "ref_id": "paid-verify-100"}},
            ],
        ) as api_mock:
            response = self.client.get(
                reverse("orders:payment_callback"),
                {"Status": "OK", "Authority": attempt.authority},
            )

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        attempt.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PAID)
        self.assertEqual(attempt.status, PaymentStatus.VERIFIED)
        self.assertEqual(attempt.ref_id, "paid-verify-100")
        self.assertEqual(self.order.version, 2)
        self.assertEqual(api_mock.call_count, 2)
        api_mock.assert_any_call(
            "POST",
            "/pg/v4/payment/inquiry.json",
            data={"authority": attempt.authority},
        )
        api_mock.assert_any_call(
            "POST",
            "/pg/v4/payment/verify.json",
            data={
                "authority": attempt.authority,
                "amount": int(attempt.amount),
            },
        )

    def test_inquiry_paid_verify_code_101_without_db_confirmation_is_not_success(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            side_effect=[
                {"data": {"status": "PAID"}},
                {"data": {"code": 101}},
            ],
        ) as api_mock:
            response = self.client.get(
                reverse("orders:payment_callback"),
                {"Status": "OK", "Authority": attempt.authority},
            )

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        attempt.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertNotEqual(attempt.status, PaymentStatus.VERIFIED)
        self.assertNotEqual(self.order.status, OrderStatus.PAID)
        self.assertEqual(api_mock.call_count, 2)

    def test_inquiry_verified_without_ref_id_finalizes_payment(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            return_value={"data": {"status": "VERIFIED"}},
        ) as api_mock:
            response = self.client.get(
                reverse("orders:payment_callback"),
                {"Status": "OK", "Authority": attempt.authority},
            )

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        attempt.refresh_from_db()

        self.assertEqual(self.order.status, OrderStatus.PAID)
        self.assertEqual(attempt.status, PaymentStatus.VERIFIED)
        self.assertEqual(attempt.ref_id, "")
        self.assertEqual(self.order.version, 2)
        api_mock.assert_called_once_with(
            "POST",
            "/pg/v4/payment/inquiry.json",
            data={"authority": attempt.authority},
        )

    def test_inquiry_verified_with_invalid_ref_id_finalizes_without_ref_id(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            return_value={"data": {"status": "VERIFIED", "ref_id": []}},
        ) as api_mock:
            response = self.client.get(
                reverse("orders:payment_callback"),
                {"Status": "OK", "Authority": attempt.authority},
            )

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        attempt.refresh_from_db()

        self.assertEqual(self.order.status, OrderStatus.PAID)
        self.assertEqual(attempt.status, PaymentStatus.VERIFIED)
        self.assertEqual(attempt.ref_id, "")
        self.assertEqual(self.order.version, 2)
        api_mock.assert_called_once_with(
            "POST",
            "/pg/v4/payment/inquiry.json",
            data={"authority": attempt.authority},
        )

    def test_inquiry_other_non_verified_statuses_do_not_mark_order_paid(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()

        for remote_status in ("IN_BANK", "FAILED", "REVERSED"):
            with self.subTest(remote_status=remote_status):
                with patch(
                    "apps.orders.services.payment._zarinpal_api",
                    return_value={"data": {"status": remote_status}},
                ) as api_mock:
                    response = self.client.get(
                        reverse("orders:payment_callback"),
                        {"Status": "OK", "Authority": attempt.authority},
                    )

                self.assertEqual(response.status_code, 302)
                self.order.refresh_from_db()
                attempt.refresh_from_db()
                self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
                self.assertEqual(attempt.status, PaymentStatus.STARTED)
                api_mock.assert_called_once_with(
                    "POST",
                    "/pg/v4/payment/inquiry.json",
                    data={"authority": attempt.authority},
                )

    def test_inquiry_unknown_or_malformed_response_does_not_mark_order_paid(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()

        invalid_responses = (
            {"data": {"status": "UNKNOWN"}},
            {},
            {"data": {}},
            None,
        )

        for remote_response in invalid_responses:
            with self.subTest(remote_response=remote_response):
                with patch(
                    "apps.orders.services.payment._zarinpal_api",
                    return_value=remote_response,
                ):
                    response = self.client.get(
                        reverse("orders:payment_callback"),
                        {"Status": "OK", "Authority": attempt.authority},
                    )

                self.assertEqual(response.status_code, 302)
                self.order.refresh_from_db()
                attempt.refresh_from_db()
                self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
                self.assertEqual(attempt.status, PaymentStatus.STARTED)

    def test_inquiry_network_failure_does_not_change_local_state(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()
        original_version = self.order.version

        with patch(
            "apps.orders.services.payment._zarinpal_api",
            side_effect=ConnectionError("network unavailable"),
        ):
            response = self.client.get(
                reverse("orders:payment_callback"),
                {"Status": "OK", "Authority": attempt.authority},
            )

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        attempt.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(self.order.version, original_version)
        self.assertEqual(attempt.status, PaymentStatus.STARTED)

    def test_callback_without_status_ok(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()
        original_version = self.order.version

        with patch("apps.orders.views.inquire_payment") as inquiry_mock:
            response = self.client.get(
                reverse("orders:payment_callback"),
                {"Authority": attempt.authority},
            )

        self.assertEqual(response.status_code, 302)
        attempt.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(attempt.status, PaymentStatus.STARTED)
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(self.order.version, original_version)
        inquiry_mock.assert_not_called()

    def test_callback_missing_authority(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()

        response = self.client.get(
            reverse("orders:payment_callback"),
            {"Status": "OK"},
        )

        self.assertEqual(response.status_code, 302)
        attempt.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(attempt.status, PaymentStatus.STARTED)
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)

    def test_callback_nok_missing_authority_does_not_change_attempt(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()

        response = self.client.get(
            reverse("orders:payment_callback"),
            {"Status": "NOK"},
        )

        self.assertEqual(response.status_code, 302)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, PaymentStatus.STARTED)

    def test_callback_unknown_authority(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()

        response = self.client.get(
            reverse("orders:payment_callback"),
            {"Status": "OK", "Authority": "unknown"},
        )

        self.assertEqual(response.status_code, 302)
        attempt.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(attempt.status, PaymentStatus.STARTED)
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)

    def test_callback_nok_unknown_authority_does_not_change_attempt(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()

        response = self.client.get(
            reverse("orders:payment_callback"),
            {"Status": "NOK", "Authority": "unknown"},
        )

        self.assertEqual(response.status_code, 302)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, PaymentStatus.STARTED)

    def test_callback_nok_does_not_change_started_attempt(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()
        original_version = self.order.version

        with patch("apps.orders.views.inquire_payment") as inquiry_mock:
            response = self.client.get(
                reverse("orders:payment_callback"),
                {"Status": "NOK", "Authority": attempt.authority},
            )

        self.assertEqual(response.status_code, 302)
        attempt.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(attempt.status, PaymentStatus.STARTED)
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(self.order.version, original_version)
        inquiry_mock.assert_not_called()

    def test_callback_nok_does_not_overwrite_other_attempt_statuses(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()

        for status in (
            PaymentStatus.VERIFYING,
            PaymentStatus.VERIFIED,
            PaymentStatus.AMBIGUOUS,
            PaymentStatus.FAILED,
        ):
            with self.subTest(status=status):
                PaymentAttempt.objects.filter(pk=attempt.pk).update(status=status)

                with patch("apps.orders.views.inquire_payment") as inquiry_mock:
                    response = self.client.get(
                        reverse("orders:payment_callback"),
                        {"Status": "NOK", "Authority": attempt.authority},
                    )

                self.assertEqual(response.status_code, 302)
                attempt.refresh_from_db()
                self.assertEqual(attempt.status, status)
                inquiry_mock.assert_not_called()

    def test_callback_session_independent(self):
        """Callback uses authority without depending on the logged-in user."""
        other_user = make_user(phone="09120000002")
        other_order = make_order(other_user, number="ORD-TEST-CALLBACK-0002")
        with patch("apps.orders.services.payment._zarinpal_api") as mock:
            mock.return_value = {"code": 100, "data": {"authority": _generate_authority()}}
            start_payment(other_order, other_user)
        authority = other_order.payment_attempts.first().authority
        self.client.force_login(self.user)
        with patch("apps.orders.services.payment._zarinpal_api") as mock:
            mock.return_value = {"data": {"status": "VERIFIED", "ref_id": "ref-12345"}}
            response = self.client.get(reverse("orders:payment_callback"), {"Status": "OK", "Authority": authority})
        self.assertEqual(response.status_code, 302)
        # Callback is session-independent: Inquiry uses authority alone.
        other_order.refresh_from_db()
        self.assertEqual(other_order.status, OrderStatus.PAID)





    def test_callback_success_logs_without_exposing_authority(self):
        self._start_payment()
        attempt = self.order.payment_attempts.first()
        authority = attempt.authority

        from apps.orders.services.payment import VerifyResult

        mock_result = VerifyResult(
            VerifyResult.VERIFIED,
            "Payment successfully verified.",
            attempt=attempt,
        )

        with self.assertLogs("apps.orders.views", level="INFO") as captured:
            with patch(
                "apps.orders.views.inquire_payment",
                return_value=mock_result,
            ) as inquiry_mock:
                response = self.client.get(
                    reverse("orders:payment_callback"),
                    {
                        "Status": "OK",
                        "Authority": authority,
                    },
                )

        log_output = "\n".join(captured.output)

        self.assertEqual(response.status_code, 302)
        self.assertIn("Payment callback received", log_output)
        self.assertIn("Payment inquiry starting", log_output)
        self.assertIn("Payment inquiry finished", log_output)
        self.assertIn("result_code=verified", log_output)
        self.assertNotIn(authority, log_output)
        inquiry_mock.assert_called_once_with(self.order, authority)

class LocalMockPaymentTest(TestCase):
    """Local mock payments are isolated from all ZarinPal SDK calls."""

    def setUp(self):
        configure_payment_test_environment(self)
        self.local_mock_env = patch.dict(os.environ, {"ZARINPAL_LOCAL_MOCK": "true"})
        self.local_mock_env.start()
        self.addCleanup(self.local_mock_env.stop)
        self.user = make_user()
        self.order = make_order(self.user, number="ORD-TEST-LOCAL-MOCK-0001")
        self.client.force_login(self.user)

    @override_settings(DEBUG=True)
    def test_start_redirects_to_local_mock_page_without_sdk_call(self):
        with patch("apps.orders.services.payment._zarinpal_api", side_effect=AssertionError("SDK must not be called")):
            response = self.client.post(reverse("orders:payment_start", kwargs={"order_id": self.order.pk}))
        self.assertEqual(response.status_code, 302)
        attempt = self.order.payment_attempts.get()
        self.assertTrue(attempt.authority.startswith(LOCAL_MOCK_AUTHORITY_PREFIX))
        self.assertEqual(attempt.status, PaymentStatus.STARTED)
        self.assertIn(reverse("orders:mock_payment", kwargs={"attempt_id": attempt.pk}), response.url)

    @override_settings(DEBUG=True)
    def test_mock_confirmation_marks_attempt_and_order_paid(self):
        with patch("apps.orders.services.payment._zarinpal_api", side_effect=AssertionError("SDK must not be called")):
            self.client.post(reverse("orders:payment_start", kwargs={"order_id": self.order.pk}))
            attempt = self.order.payment_attempts.get()
            response = self.client.post(reverse("orders:mock_payment", kwargs={"attempt_id": attempt.pk}))
        self.assertEqual(response.status_code, 302)
        attempt.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(attempt.status, PaymentStatus.VERIFIED)
        self.assertEqual(attempt.ref_id, f"LOCAL-MOCK-{attempt.pk}")
        self.assertIsNotNone(attempt.verified_at)
        self.assertEqual(self.order.status, OrderStatus.PAID)
        self.assertEqual(self.order.version, 2)

    @override_settings(DEBUG=True)
    def test_duplicate_mock_confirmation_is_idempotent(self):
        start_payment(self.order, self.user)
        attempt = self.order.payment_attempts.get()
        complete_local_mock_payment(attempt.pk, self.user)
        result = complete_local_mock_payment(attempt.pk, self.user)
        self.assertEqual(result.code, "already_verified")
        self.order.refresh_from_db()
        self.assertEqual(self.order.version, 2)

    @override_settings(DEBUG=True)
    def test_zarinpal_callback_never_verifies_mock_authority(self):
        start_payment(self.order, self.user)
        attempt = self.order.payment_attempts.get()
        with patch("apps.orders.views.inquire_payment") as inquiry_mock:
            response = self.client.get(reverse("orders:payment_callback"), {"Status": "OK", "Authority": attempt.authority})
        self.assertEqual(response.status_code, 302)
        inquiry_mock.assert_not_called()
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)

    @override_settings(DEBUG=False)
    def test_local_mock_is_rejected_when_debug_is_false(self):
        response = self.client.post(reverse("orders:payment_start", kwargs={"order_id": self.order.pk}))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.order.payment_attempts.count(), 0)

    @override_settings(DEBUG=True)
    def test_another_user_cannot_open_or_confirm_mock_attempt(self):
        start_payment(self.order, self.user)
        attempt = self.order.payment_attempts.get()
        other_user = make_user(phone="09120000009")
        self.client.force_login(other_user)
        response = self.client.get(reverse("orders:mock_payment", kwargs={"attempt_id": attempt.pk}))
        self.assertEqual(response.status_code, 404)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)


class OrderAdminConcurrencyTest(TestCase):
    """Real HTTP tests for OrderAdmin concurrency protection."""

    def setUp(self):
        self.user = make_user(phone="09120000991")
        self.admin_user = User.objects.create_superuser(
            phone="09120000992",
            password="Admin-Test-Password-123!",
        )
        self.order = make_order(
            self.user,
            number="ORD-TEST-ADMIN-0001",
        )
        self.change_url = reverse(
            "admin:orders_order_change",
            args=[self.order.pk],
        )
        self.client.force_login(self.admin_user)

    def _get_form_data(self, order=None):
        from html.parser import HTMLParser

        class InputParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.fields = {}

            def handle_starttag(self, tag, attrs):
                if tag == "input":
                    attrs = dict(attrs)
                    name = attrs.get("name")
                    if name:
                        self.fields[name] = attrs.get("value", "")

        order = order or self.order
        url = reverse(
            "admin:orders_order_change",
            args=[order.pk],
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        parser = InputParser()
        parser.feed(response.content.decode(response.charset or "utf-8"))

        data = parser.fields
        self.assertIn("_zarinpal_orig_token", data)
        self.assertTrue(data["_zarinpal_orig_token"])

        # The inline management fields and hidden inputs are taken
        # directly from the real Admin GET response.
        data["status"] = order.status
        return data

    def _post_change(self, data):
        return self.client.post(self.change_url, data)

    def test_get_change_view_contains_valid_bound_token(self):
        from django.core.signing import loads

        data = self._get_form_data()
        payload = loads(
            data["_zarinpal_orig_token"],
            salt="kalanology.orders.admin.token",
            max_age=900,
        )

        self.assertEqual(payload["order_pk"], self.order.pk)
        self.assertEqual(payload["admin_user_pk"], self.admin_user.pk)
        self.assertEqual(payload["version"], self.order.version)
        self.assertIsInstance(payload["form_id"], str)

    def test_valid_post_changes_status_and_increments_version(self):
        data = self._get_form_data()
        data["status"] = OrderStatus.PROCESSING

        original_version = self.order.version
        original_items = list(
            self.order.items.values_list(
                "id", "product_title", "quantity", "line_total"
            )
        )

        response = self._post_change(data)

        self.assertEqual(response.status_code, 302)

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PROCESSING)
        self.assertEqual(self.order.version, original_version + 1)

        self.assertEqual(
            list(
                self.order.items.values_list(
                    "id", "product_title", "quantity", "line_total"
                )
            ),
            original_items,
        )

    def test_post_without_token_is_rejected(self):
        data = self._get_form_data()
        data.pop("_zarinpal_orig_token")

        response = self._post_change(data)

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(self.order.version, 1)

    def test_tampered_token_is_rejected(self):
        data = self._get_form_data()
        data["_zarinpal_orig_token"] += "tampered"
        data["status"] = OrderStatus.PROCESSING

        response = self._post_change(data)

        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(self.order.version, 1)

    def test_token_for_another_order_is_rejected(self):
        other_order = make_order(
            self.user,
            number="ORD-TEST-ADMIN-0002",
        )
        other_data = self._get_form_data(other_order)
        data = self._get_form_data()
        data["_zarinpal_orig_token"] = other_data["_zarinpal_orig_token"]
        data["status"] = OrderStatus.PROCESSING

        response = self._post_change(data)

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(self.order.version, 1)

    def test_token_for_another_admin_is_rejected(self):
        other_admin = User.objects.create_superuser(
            phone="09120000993",
            password="Another-Admin-Password-123!",
        )

        self.client.force_login(other_admin)
        other_data = self._get_form_data()
        self.client.force_login(self.admin_user)

        data = self._get_form_data()
        data["_zarinpal_orig_token"] = other_data["_zarinpal_orig_token"]
        data["status"] = OrderStatus.PROCESSING

        response = self._post_change(data)

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(self.order.version, 1)

    def test_stale_version_token_is_rejected(self):
        data = self._get_form_data()

        Order.objects.filter(pk=self.order.pk).update(version=2)

        data["status"] = OrderStatus.PROCESSING
        response = self._post_change(data)

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(self.order.version, 2)

    def test_noop_save_does_not_increment_version(self):
        data = self._get_form_data()
        data["status"] = self.order.status

        response = self._post_change(data)

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.PENDING_PAYMENT)
        self.assertEqual(self.order.version, 1)
