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

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import Client, TestCase
from django.urls import reverse

from apps.cart.models import CartItem
from apps.cart.services.cart import get_or_create_user_cart
from apps.catalog.models import Product
from apps.suppliers.models import Supplier, SupplierProduct

from .forms import CheckoutForm
from .models import Order, OrderItem, OrderStatus, Shipment
from .services.checkout import EMPTY_CART_MESSAGE, CheckoutError, place_order
from .services.numbering import build_order_number, placeholder_number

User = get_user_model()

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
    defaults = dict(RECIPIENT, items_total=PRICE, total_price=PRICE)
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
        self.assertTrue(s2.is_cod)
