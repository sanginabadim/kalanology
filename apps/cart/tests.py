"""Phase 5 tests — shopping cart.

Three things are pinned here:

* the guest cart (session) and the stored cart (database) behave identically
  through the same views and services;
* prices and suppliers are never stored — every read goes through the Phase 4
  services;
* the one-time merge at login is deterministic and idempotent.
"""

from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from apps.catalog.models import Product
from apps.suppliers.models import Supplier, SupplierProduct

from .models import CART_MAX_DISTINCT_ITEMS, CART_MAX_QUANTITY, Cart, CartItem
from .services.merge import merge_session_cart_into_user
from .services.session_cart import (
    CART_SESSION_KEY,
    add_session_quantity,
    get_session_cart,
    remove_session_item,
    session_cart_quantity,
)

User = get_user_model()

PRICE = Decimal("1000000")


def make_user(phone="09120000001", **kwargs):
    """Create a phone-only user."""
    return User.objects.create_user(phone=phone, **kwargs)


def make_product(title="محصول سبد خرید", **kwargs):
    """Create a catalog product (priced by default)."""
    kwargs.setdefault("selling_price", PRICE)
    return Product.objects.create(title=title, **kwargs)


def make_supplier(name="تأمین‌کننده سبد", **kwargs):
    return Supplier.objects.create(name=name, **kwargs)


def make_supply(product, supplier, **kwargs):
    """Create an available supply row for ``product``."""
    defaults = {
        "supplier_cost": Decimal("500000"),
        "availability": SupplierProduct.Availability.AVAILABLE,
    }
    defaults.update(kwargs)
    return SupplierProduct.objects.create(product=product, supplier=supplier, **defaults)


class FakeSMSService:
    """Captures the OTP code instead of sending an SMS (login-flow tests)."""

    def __init__(self):
        self.last_code = None

    def send_otp(self, phone, code):
        self.last_code = code


def login_with_otp(client, phone, follow=True):
    """Log ``client`` in through the real phone/OTP flow (SMS mocked)."""
    sms = FakeSMSService()
    with mock.patch("apps.accounts.services.otp.get_sms_service", return_value=sms):
        client.post(reverse("accounts:login"), {"phone": phone})
    return client.post(
        reverse("accounts:verify"),
        {"phone": phone, "code": sms.last_code},
        follow=follow,
    )


class CartTestCase(TestCase):
    """Shared fixtures: one purchasable product and cart helpers."""

    def setUp(self):
        self.product = make_product()
        self.supplier = make_supplier()
        make_supply(self.product, self.supplier)

    # -- request helpers ---------------------------------------------------
    def add(self, product=None, quantity=1, follow=True, **extra):
        data = {"product_id": (product or self.product).pk, "quantity": quantity}
        data.update(extra)
        return self.client.post(reverse("cart:add"), data, follow=follow)

    def update(self, product=None, quantity=1, follow=True):
        return self.client.post(
            reverse("cart:update"),
            {"product_id": (product or self.product).pk, "quantity": quantity},
            follow=follow,
        )

    def remove(self, product=None, follow=True):
        return self.client.post(
            reverse("cart:remove"),
            {"product_id": (product or self.product).pk},
            follow=follow,
        )

    def clear(self, follow=True):
        return self.client.post(reverse("cart:clear"), follow=follow)

    def detail(self):
        return self.client.get(reverse("cart:detail"))

    def session_cart(self):
        return self.client.session.get(CART_SESSION_KEY)

    def set_session_cart(self, cart):
        session = self.client.session
        session[CART_SESSION_KEY] = {
            str(product_id): quantity for product_id, quantity in cart.items()
        }
        session.save()

    def lines(self, response=None):
        return (response or self.detail()).context["lines"]

    def summary(self, response=None):
        return (response or self.detail()).context["summary"]

    def bulk_purchasable_products(self, count, start=0):
        """Fast fixture for the guest limit test (bulk_create needs slugs)."""
        products = Product.objects.bulk_create(
            [
                Product(
                    title=f"محصول گروهی {index}",
                    slug=f"bulk-{index}",
                    selling_price=PRICE,
                )
                for index in range(start, start + count)
            ]
        )
        SupplierProduct.objects.bulk_create(
            [
                SupplierProduct(
                    product=product,
                    supplier=self.supplier,
                    supplier_cost=Decimal("500000"),
                )
                for product in products
            ]
        )
        return products

    def build_request(self, user=None, data=None):
        """A bare request carrying the test client's session."""
        request = RequestFactory().post("/cart/", data or {})
        request.session = self.client.session
        request.user = user if user is not None else AnonymousUser()
        return request


class CartModelTest(TestCase):
    """``Cart`` / ``CartItem``: ownership, uniqueness and quantity limits."""

    def setUp(self):
        self.user = make_user()
        self.product = make_product()
        self.cart = Cart.objects.create(user=self.user)

    def test_cart_str_contains_the_user(self):
        self.assertIn(self.user.phone, str(self.cart))

    def test_one_cart_per_user_is_enforced_by_the_database(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Cart.objects.create(user=self.user)

    def test_item_str_shows_product_and_quantity(self):
        item = CartItem.objects.create(cart=self.cart, product=self.product, quantity=3)
        self.assertIn(self.product.title, str(item))
        self.assertIn("3", str(item))

    def test_one_row_per_product_per_cart(self):
        CartItem.objects.create(cart=self.cart, product=self.product)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CartItem.objects.create(cart=self.cart, product=self.product)

    def test_quantity_limits_are_enforced_by_the_database(self):
        for quantity in (0, CART_MAX_QUANTITY + 1):
            with self.subTest(quantity=quantity):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        CartItem.objects.create(
                            cart=self.cart, product=self.product, quantity=quantity
                        )

    def test_clean_rejects_an_out_of_range_quantity_with_a_persian_message(self):
        item = CartItem(cart=self.cart, product=self.product, quantity=0)
        with self.assertRaises(ValidationError) as ctx:
            item.full_clean()
        self.assertIn("تعداد باید بین", ctx.exception.message_dict["quantity"][0])

    def test_deleting_a_product_deletes_its_cart_rows(self):
        CartItem.objects.create(cart=self.cart, product=self.product)
        self.product.delete()
        self.assertFalse(CartItem.objects.exists())

    def test_deleting_a_user_deletes_the_cart(self):
        CartItem.objects.create(cart=self.cart, product=self.product)
        self.user.delete()
        self.assertFalse(Cart.objects.exists())
        self.assertFalse(CartItem.objects.exists())


class SessionCartServiceTest(CartTestCase):
    """The guest cart survives junk session data without raising."""

    def test_empty_session_has_an_empty_cart(self):
        self.assertEqual(get_session_cart(self.build_request()), {})

    def test_quantities_round_trip_through_the_session(self):
        product_id = self.product.pk
        request = self.build_request()

        add_session_quantity(request, product_id, 2)
        add_session_quantity(request, product_id, 3)
        self.assertEqual(get_session_cart(request), {product_id: 5})
        self.assertEqual(request.session[CART_SESSION_KEY], {str(product_id): 5})
        self.assertEqual(session_cart_quantity(request), 5)

        self.assertTrue(remove_session_item(request, product_id))
        self.assertEqual(get_session_cart(request), {})
        self.assertIsNone(request.session.get(CART_SESSION_KEY))

    def test_quantity_is_capped_at_the_maximum(self):
        request = self.build_request()
        add_session_quantity(request, self.product.pk, 95)
        add_session_quantity(request, self.product.pk, 10)
        self.assertEqual(get_session_cart(request), {self.product.pk: CART_MAX_QUANTITY})

    def test_a_non_dict_session_value_is_ignored(self):
        self.set_session_cart({})
        session = self.client.session
        session[CART_SESSION_KEY] = "not-a-cart"
        session.save()
        self.assertEqual(get_session_cart(self.build_request()), {})

    def test_corrupted_entries_are_dropped(self):
        session = self.client.session
        session[CART_SESSION_KEY] = {
            "abc": 2,  # not an id
            "-5": 2,  # negative id
            "0": 2,  # zero id
            "7": "x",  # not a quantity
            "8": 0,  # below the minimum
            "9": CART_MAX_QUANTITY + 1,  # above the maximum
            str(self.product.pk): 4,  # the only valid entry
        }
        session.save()
        self.assertEqual(get_session_cart(self.build_request()), {self.product.pk: 4})


class GuestCartTest(CartTestCase):
    """The guest cart through the real views (session storage)."""

    def test_add_puts_the_product_in_the_session(self):
        response = self.add(quantity=2)
        self.assertEqual(self.session_cart(), {str(self.product.pk): 2})
        self.assertContains(response, "محصول به سبد خرید اضافه شد")

    def test_adding_the_same_product_accumulates(self):
        self.add(quantity=2)
        self.add(quantity=3)
        self.assertEqual(self.session_cart(), {str(self.product.pk): 5})

    def test_quantity_stops_at_the_maximum(self):
        self.add(quantity=95)
        self.add(quantity=10)
        self.assertEqual(self.session_cart(), {str(self.product.pk): CART_MAX_QUANTITY})

    def test_invalid_quantities_are_rejected(self):
        for quantity in ("0", "-1", "2.5", "abc", str(CART_MAX_QUANTITY + 1)):
            with self.subTest(quantity=quantity):
                response = self.add(quantity=quantity)
                self.assertFalse(self.session_cart())
                self.assertContains(response, "تعداد")

    def test_add_without_a_product_id_is_rejected(self):
        response = self.client.post(reverse("cart:add"), {"quantity": 1}, follow=True)
        self.assertFalse(self.session_cart())
        self.assertContains(response, "محصول مورد نظر پیدا نشد")

    def test_add_with_a_non_numeric_product_id_is_rejected(self):
        response = self.client.post(
            reverse("cart:add"), {"product_id": "abc", "quantity": 1}, follow=True
        )
        self.assertFalse(self.session_cart())
        self.assertContains(response, "محصول مورد نظر پیدا نشد")

    def test_add_with_an_unknown_product_id_is_rejected(self):
        response = self.client.post(
            reverse("cart:add"), {"product_id": 999999, "quantity": 1}, follow=True
        )
        self.assertFalse(self.session_cart())
        self.assertContains(response, "محصول مورد نظر پیدا نشد")

    def test_inactive_product_cannot_be_added(self):
        product = make_product(title="محصول غیرفعال", is_active=False)
        make_supply(product, self.supplier)
        response = self.add(product=product)
        self.assertFalse(self.session_cart())
        self.assertContains(response, "عرضه نمی‌شود")

    def test_product_without_an_effective_supplier_cannot_be_added(self):
        product = make_product(title="محصول بدون تأمین‌کننده")
        response = self.add(product=product)
        self.assertFalse(self.session_cart())
        self.assertContains(response, "تأمین‌کننده فعالی ندارد")

    def test_product_without_an_effective_price_cannot_be_added(self):
        product = make_product(title="محصول بی‌قیمت", selling_price=None)
        make_supply(product, self.supplier)
        response = self.add(product=product)
        self.assertFalse(self.session_cart())
        self.assertContains(response, "قیمت این محصول هنوز تعیین نشده")

    def test_update_sets_the_quantity(self):
        self.add(quantity=2)
        response = self.update(quantity=7)
        self.assertEqual(self.session_cart(), {str(self.product.pk): 7})
        self.assertContains(response, "تعداد کالا به‌روزرسانی شد")

    def test_update_rejects_an_invalid_quantity(self):
        self.add(quantity=2)
        response = self.update(quantity=0)
        self.assertEqual(self.session_cart(), {str(self.product.pk): 2})
        self.assertContains(response, "تعداد")

    def test_update_of_a_product_outside_the_cart_is_rejected(self):
        response = self.update(quantity=3)
        self.assertFalse(self.session_cart())
        self.assertContains(response, "در سبد خرید شما نیست")

    def test_remove_takes_the_product_out(self):
        self.add(quantity=2)
        response = self.remove()
        self.assertIsNone(self.session_cart())
        self.assertContains(response, "کالا از سبد خرید حذف شد")

    def test_remove_of_a_product_outside_the_cart_is_rejected(self):
        response = self.remove()
        self.assertContains(response, "در سبد خرید شما نیست")

    def test_clear_empties_the_cart(self):
        self.add(quantity=2)
        response = self.clear()
        self.assertIsNone(self.session_cart())
        self.assertContains(response, "سبد خرید خالی شد")

    def test_empty_cart_page_shows_the_empty_state(self):
        response = self.detail()
        print("CHECKOUT REDIRECT:", response.status_code, response.get("Location"))
        print("CHECKOUT MESSAGES:", list(response.wsgi_request._messages))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "سبد خرید شما خالی است")
        self.assertContains(response, reverse("catalog:product_list"))

    def test_the_cart_survives_between_requests(self):
        second = make_product(title="محصول دوم")
        make_supply(second, self.supplier)

        self.add(quantity=2)
        self.add(product=second, quantity=1)

        lines = self.lines()
        self.assertEqual([line.quantity for line in lines], [2, 1])
        self.assertEqual(self.summary().total_quantity, 3)

    def test_a_deleted_product_is_skipped_without_an_error(self):
        session = self.client.session
        session[CART_SESSION_KEY] = {"999999": 2}
        session.save()

        response = self.detail()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["lines"], [])
        self.assertContains(response, "سبد خرید شما خالی است")

    def test_guest_cart_refuses_a_further_distinct_product_when_full(self):
        products = self.bulk_purchasable_products(CART_MAX_DISTINCT_ITEMS)
        self.set_session_cart({product.pk: 1 for product in products})

        extra = self.bulk_purchasable_products(1, start=CART_MAX_DISTINCT_ITEMS)[0]
        response = self.add(product=extra)

        cart = self.session_cart()
        self.assertEqual(len(cart), CART_MAX_DISTINCT_ITEMS)
        self.assertNotIn(str(extra.pk), cart)
        self.assertContains(response, "محصول متفاوت")

    def test_guest_cart_still_accumulates_an_existing_product_when_full(self):
        products = self.bulk_purchasable_products(CART_MAX_DISTINCT_ITEMS)
        self.set_session_cart({product.pk: 1 for product in products})

        first = products[0]
        self.add(product=first, quantity=3)
        self.assertEqual(self.session_cart()[str(first.pk)], 4)


class AuthenticatedCartTest(CartTestCase):
    """The stored cart (database) of a logged-in user."""

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client.force_login(self.user)

    def stored_item(self, product=None):
        return CartItem.objects.filter(
            cart__user=self.user, product=product or self.product
        ).first()

    def test_add_creates_the_cart_and_the_row(self):
        response = self.add(quantity=2)
        self.assertEqual(Cart.objects.filter(user=self.user).count(), 1)
        self.assertEqual(self.stored_item().quantity, 2)
        self.assertContains(response, "محصول به سبد خرید اضافه شد")

    def test_adding_the_same_product_accumulates_in_one_row(self):
        self.add(quantity=2)
        self.add(quantity=3)
        self.assertEqual(self.stored_item().quantity, 5)
        self.assertEqual(CartItem.objects.count(), 1)
        self.assertEqual(Cart.objects.count(), 1)

    def test_quantity_stops_at_the_maximum(self):
        self.add(quantity=95)
        self.add(quantity=10)
        self.assertEqual(self.stored_item().quantity, CART_MAX_QUANTITY)

    def test_update_sets_the_quantity(self):
        self.add(quantity=2)
        response = self.update(quantity=8)
        self.assertEqual(self.stored_item().quantity, 8)
        self.assertContains(response, "تعداد کالا به‌روزرسانی شد")

    def test_remove_deletes_only_that_row(self):
        self.add(quantity=2)
        response = self.remove()
        self.assertFalse(CartItem.objects.exists())
        self.assertTrue(Cart.objects.filter(user=self.user).exists())
        self.assertContains(response, "کالا از سبد خرید حذف شد")

    def test_clear_deletes_all_rows_and_keeps_the_cart(self):
        second = make_product(title="محصول دوم")
        make_supply(second, self.supplier)
        self.add(quantity=2)
        self.add(product=second, quantity=1)

        self.clear()

        self.assertFalse(CartItem.objects.exists())
        self.assertTrue(Cart.objects.filter(user=self.user).exists())

    def test_the_stored_cart_survives_a_new_session(self):
        self.add(quantity=2)
        other_client = Client()
        other_client.force_login(self.user)

        response = other_client.get(reverse("cart:detail"))
        self.assertEqual(response.context["lines"][0].quantity, 2)

    def test_a_logged_in_user_never_uses_the_session_cart(self):
        self.add(quantity=1)
        self.assertIsNone(self.session_cart())

    def test_each_user_has_their_own_cart(self):
        self.add(quantity=1)
        other_client = Client()
        other_client.force_login(make_user(phone="09120000002"))

        response = other_client.get(reverse("cart:detail"))
        self.assertEqual(response.context["lines"], [])
        self.assertContains(response, "سبد خرید شما خالی است")

    def test_inactive_product_cannot_be_added(self):
        product = make_product(title="محصول غیرفعال", is_active=False)
        response = self.add(product=product)
        self.assertFalse(CartItem.objects.exists())
        self.assertContains(response, "عرضه نمی‌شود")

    def test_update_of_a_product_outside_the_cart_is_rejected(self):
        response = self.update(quantity=3)
        self.assertFalse(CartItem.objects.exists())
        self.assertContains(response, "در سبد خرید شما نیست")

    def test_clear_of_an_empty_cart_is_harmless(self):
        response = self.clear()
        self.assertContains(response, "سبد خرید خالی شد")


class CartMergeTest(CartTestCase):
    """The guest → user hand-over logic itself."""

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def merge(self, guest_cart):
        """Run the merge with an explicit snapshot (as the login view does)."""
        return merge_session_cart_into_user(self.build_request(), self.user, guest_cart)

    def merged_item(self, product=None):
        return CartItem.objects.get(
            cart__user=self.user, product=product or self.product
        )

    def test_a_new_product_is_carried_over(self):
        report = self.merge({self.product.pk: 2})
        self.assertEqual(report.added, 1)
        self.assertEqual(self.merged_item().quantity, 2)

    def test_an_existing_product_is_summed(self):
        cart = Cart.objects.create(user=self.user)
        CartItem.objects.create(cart=cart, product=self.product, quantity=3)

        report = self.merge({self.product.pk: 2})

        self.assertEqual(report.merged, 1)
        self.assertEqual(self.merged_item().quantity, 5)

    def test_the_sum_stops_at_the_maximum(self):
        cart = Cart.objects.create(user=self.user)
        CartItem.objects.create(cart=cart, product=self.product, quantity=80)

        self.merge({self.product.pk: 30})

        self.assertEqual(self.merged_item().quantity, CART_MAX_QUANTITY)

    def test_an_empty_guest_cart_changes_nothing(self):
        report = self.merge({})
        self.assertEqual((report.added, report.merged, report.skipped), (0, 0, 0))
        self.assertFalse(Cart.objects.filter(user=self.user).exists())

    def test_products_already_in_the_stored_cart_are_untouched(self):
        stored = make_product(title="محصول ذخیره‌شده")
        make_supply(stored, self.supplier)
        cart = Cart.objects.create(user=self.user)
        CartItem.objects.create(cart=cart, product=stored, quantity=4)

        self.merge({self.product.pk: 2})

        self.assertEqual(CartItem.objects.get(cart=cart, product=stored).quantity, 4)
        self.assertEqual(self.merged_item().quantity, 2)

    def test_a_missing_product_is_skipped_and_counted(self):
        report = self.merge({999999: 2})
        self.assertEqual(report.skipped, 1)
        self.assertFalse(CartItem.objects.exists())

    def test_an_inactive_product_is_skipped_and_counted(self):
        inactive = make_product(title="محصول غیرفعال", is_active=False)
        report = self.merge({inactive.pk: 2})
        self.assertEqual(report.skipped, 1)
        self.assertFalse(CartItem.objects.exists())

    def test_a_product_without_an_effective_supplier_is_carried_over(self):
        product = make_product(title="محصول بدون تأمین‌کننده")

        report = self.merge({product.pk: 2})

        self.assertEqual(report.added, 1)
        self.client.force_login(self.user)
        line = self.lines()[0]
        self.assertFalse(line.is_available)
        self.assertIsNone(line.line_total)
        self.assertContains(self.detail(), "قابل خرید نیست")

    def test_the_report_counts_everything_it_touched(self):
        cart = Cart.objects.create(user=self.user)
        CartItem.objects.create(cart=cart, product=self.product, quantity=1)
        other = make_product(title="محصول دوم")
        make_supply(other, self.supplier)

        report = self.merge({self.product.pk: 1, other.pk: 1, 999999: 1})

        self.assertEqual((report.added, report.merged, report.skipped), (1, 1, 1))
        self.assertEqual(report.total, 2)

    def test_the_merge_is_capped_for_every_carried_product(self):
        products = self.bulk_purchasable_products(3)

        report = self.merge({product.pk: CART_MAX_QUANTITY for product in products})

        self.assertEqual(report.added, 3)
        self.assertEqual(
            list(CartItem.objects.values_list("quantity", flat=True)),
            [CART_MAX_QUANTITY] * 3,
        )

    def test_the_session_cart_is_dropped_after_the_merge(self):
        self.set_session_cart({self.product.pk: 2})
        request = self.build_request()

        merge_session_cart_into_user(request, self.user, {self.product.pk: 2})

        self.assertIsNone(request.session.get(CART_SESSION_KEY))


class LoginMergeIntegrationTest(CartTestCase):
    """The merge wired into the real phone/OTP login flow."""

    PHONE = "09120000042"

    def test_login_moves_the_guest_cart_into_the_stored_cart(self):
        self.add(quantity=2)

        login_with_otp(self.client, self.PHONE)

        user = User.objects.get(phone=self.PHONE)
        item = CartItem.objects.get(cart__user=user)
        self.assertEqual(item.quantity, 2)
        self.assertIsNone(self.client.session.get(CART_SESSION_KEY))

    def test_a_second_guest_cart_is_added_to_the_existing_stored_cart(self):
        self.add(quantity=2)
        login_with_otp(self.client, self.PHONE)
        user = User.objects.get(phone=self.PHONE)

        self.client.post(reverse("accounts:logout"))
        self.add(quantity=5)  # logged out again → back to the session cart
        login_with_otp(self.client, self.PHONE)

        self.assertEqual(CartItem.objects.get(cart__user=user).quantity, 7)

    def test_an_empty_guest_cart_creates_no_stored_cart(self):
        login_with_otp(self.client, "09120000044")
        self.assertFalse(Cart.objects.exists())

    def test_skipped_guest_products_are_reported_after_login(self):
        session = self.client.session
        session[CART_SESSION_KEY] = {"999999": 1}
        session.save()

        response = login_with_otp(self.client, "09120000043")

        self.assertContains(response, "نادیده گرفته شدند")


class CartPricingTest(CartTestCase):
    """Prices always come from Phase 4, never from the client or the cart."""

    def test_the_effective_price_is_used(self):
        self.add(quantity=2)
        line = self.lines()[0]
        self.assertEqual(line.unit_price, PRICE)
        self.assertEqual(line.line_total, PRICE * 2)
        self.assertEqual(self.summary().total_price, PRICE * 2)

    def test_the_discount_price_is_what_gets_clamped(self):
        product = make_product(
            title="محصول تخفیف‌دار",
            selling_price=Decimal("2000000"),
            discount_price=Decimal("700000"),
        )
        make_supply(
            product,
            self.supplier,
            min_selling_price=Decimal("900000"),
        )

        self.add(product=product, quantity=1)

        line = self.lines()[0]
        self.assertEqual(line.unit_price, Decimal("900000"))

    def test_the_announced_minimum_raises_the_price(self):
        make_supply(
            self.product,
            make_supplier(name="گران‌فروش", priority=5),
            min_selling_price=Decimal("1500000"),
        )
        self.add(quantity=1)
        self.assertEqual(self.lines()[0].unit_price, Decimal("1500000"))

    def test_the_announced_maximum_caps_the_price(self):
        make_supply(
            self.product,
            make_supplier(name="ارزان‌فروش", priority=5),
            max_selling_price=Decimal("800000"),
        )
        self.add(quantity=1)
        self.assertEqual(self.lines()[0].unit_price, Decimal("800000"))

    def test_the_highest_priority_supplier_wins(self):
        make_supply(self.product, make_supplier(name="معمولی"), min_selling_price=Decimal("3000000"))
        make_supply(
            self.product,
            make_supplier(name="مهم", priority=5),
            min_selling_price=Decimal("1500000"),
        )
        self.add(quantity=1)
        self.assertEqual(self.lines()[0].unit_price, Decimal("1500000"))

    def test_the_cheaper_supplier_wins_on_equal_priority(self):
        make_supply(
            self.product,
            make_supplier(name="گران", priority=2),
            supplier_cost=Decimal("900000"),
            min_selling_price=Decimal("2500000"),
        )
        make_supply(
            self.product,
            make_supplier(name="ارزان", priority=2),
            supplier_cost=Decimal("500000"),
            min_selling_price=Decimal("1500000"),
        )
        self.add(quantity=1)
        self.assertEqual(self.lines()[0].unit_price, Decimal("1500000"))

    def test_the_total_is_the_sum_of_the_line_totals(self):
        second = make_product(title="محصول دوم", selling_price=Decimal("250000"))
        make_supply(second, self.supplier)

        self.add(quantity=2)
        self.add(product=second, quantity=3)

        summary = self.summary()
        self.assertEqual(summary.total_price, Decimal("2750000"))
        self.assertEqual(summary.total_quantity, 5)
        self.assertIsInstance(summary.total_price, Decimal)

    def test_the_money_value_is_rendered_server_side_in_persian_digits(self):
        self.add(quantity=1)
        self.assertContains(self.detail(), "۱,۰۰۰,۰۰۰")

    def test_an_unavailable_item_stays_in_the_cart_but_leaves_the_total(self):
        self.add(quantity=2)
        SupplierProduct.objects.update(
            availability=SupplierProduct.Availability.OUT_OF_STOCK
        )

        response = self.detail()
        line = response.context["lines"][0]
        summary = response.context["summary"]

        self.assertFalse(line.is_available)
        self.assertIsNone(line.line_total)
        self.assertEqual(summary.total_price, Decimal("0"))
        self.assertEqual(summary.unavailable_count, 1)
        self.assertContains(response, "قابل خرید نیست")
        self.assertEqual(self.session_cart(), {str(self.product.pk): 2})

    def test_an_item_stays_visible_when_its_product_is_deactivated(self):
        self.add(quantity=1)
        Product.objects.filter(pk=self.product.pk).update(is_active=False)

        response = self.detail()
        self.assertFalse(response.context["lines"][0].is_available)
        self.assertContains(response, "عرضه نمی‌شود")
        self.assertEqual(response.context["summary"].total_price, Decimal("0"))

    def test_the_effective_supplier_is_not_stored_on_the_cart(self):
        self.add(quantity=1)
        field_names = {field.name for field in CartItem._meta.get_fields()}
        self.assertNotIn("supplier", field_names)
        self.assertNotIn("supplier_product", field_names)
        self.assertNotIn("price", field_names)
        self.assertNotIn("unit_price", field_names)
        self.assertEqual(field_names & {"product", "quantity", "cart"}, {"product", "quantity", "cart"})


class CartSecurityTest(CartTestCase):
    """CSRF, client tampering, ownership and HTTP method rules."""

    def csrf_client(self):
        return Client(enforce_csrf_checks=True)

    def test_add_without_a_csrf_token_is_rejected(self):
        client = self.csrf_client()
        response = client.post(
            reverse("cart:add"), {"product_id": self.product.pk, "quantity": 1}
        )
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(client.session.get(CART_SESSION_KEY))

    def test_update_without_a_csrf_token_is_rejected(self):
        client = self.csrf_client()
        response = client.post(
            reverse("cart:update"), {"product_id": self.product.pk, "quantity": 1}
        )
        self.assertEqual(response.status_code, 403)

    def test_remove_without_a_csrf_token_is_rejected(self):
        client = self.csrf_client()
        response = client.post(reverse("cart:remove"), {"product_id": self.product.pk})
        self.assertEqual(response.status_code, 403)

    def test_clear_without_a_csrf_token_is_rejected(self):
        client = self.csrf_client()
        response = client.post(reverse("cart:clear"))
        self.assertEqual(response.status_code, 403)

    def test_add_with_a_csrf_token_succeeds(self):
        client = self.csrf_client()
        client.get(reverse("catalog:product_detail", args=[self.product.slug]))
        token = client.cookies["csrftoken"].value

        response = client.post(
            reverse("cart:add"),
            {
                "product_id": self.product.pk,
                "quantity": 1,
                "csrfmiddlewaretoken": token,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(client.session.get(CART_SESSION_KEY), {str(self.product.pk): 1})

    def test_state_changing_endpoints_reject_get(self):
        for name in ("add", "update", "remove", "clear"):
            with self.subTest(endpoint=name):
                response = self.client.get(reverse(f"cart:{name}"))
                self.assertEqual(response.status_code, 405)

    def test_client_supplied_prices_and_totals_are_ignored(self):
        response = self.add(
            quantity=2,
            price="1",
            unit_price="1",
            supplier_price="1",
            line_total="1",
            total="1",
        )

        line = response.context["lines"][0]
        self.assertEqual(line.unit_price, PRICE)
        self.assertEqual(line.line_total, PRICE * 2)
        self.assertEqual(response.context["summary"].total_price, PRICE * 2)

    def test_one_user_cannot_remove_another_users_item(self):
        alice = make_user(phone="09120000011")
        bob = make_user(phone="09120000012")

        self.client.force_login(alice)
        self.add(quantity=1)

        self.client.force_login(bob)
        response = self.remove()  # the same product id, a different user

        self.assertContains(response, "در سبد خرید شما نیست")
        self.assertTrue(CartItem.objects.filter(cart__user=alice).exists())
        self.assertFalse(CartItem.objects.filter(cart__user=bob).exists())

    def test_one_user_cannot_clear_another_users_cart(self):
        alice = make_user(phone="09120000013")
        bob = make_user(phone="09120000014")

        self.client.force_login(alice)
        self.add(quantity=1)

        self.client.force_login(bob)
        self.clear()

        self.assertTrue(CartItem.objects.filter(cart__user=alice).exists())

    def test_cart_urls_stay_free_of_any_database_ids(self):
        self.assertEqual(reverse("cart:detail"), "/cart/")
        self.assertEqual(reverse("cart:add"), "/cart/add/")
        self.assertEqual(reverse("cart:update"), "/cart/update/")
        self.assertEqual(reverse("cart:remove"), "/cart/remove/")
        self.assertEqual(reverse("cart:clear"), "/cart/clear/")


class CartUiTest(CartTestCase):
    """Minimal Persian RTL UI additions."""

    def test_the_cart_page_renders_the_shared_rtl_layout(self):
        response = self.detail()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'dir="rtl"')
        self.assertContains(response, "سبد خرید")

    def test_the_navbar_links_to_the_cart(self):
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, reverse("cart:detail"))

    def test_the_navbar_badge_shows_the_item_count(self):
        self.add(quantity=2)
        self.assertRegex(self.detail().content.decode(), r"badge[^>]*>۲</span>")

    def test_the_product_page_offers_adding_to_the_cart(self):
        response = self.client.get(
            reverse("catalog:product_detail", args=[self.product.slug])
        )
        self.assertContains(response, reverse("cart:add"))
        self.assertContains(response, "افزودن به سبد خرید")
        self.assertContains(response, 'name="product_id"')

    def test_the_empty_state_links_back_to_the_catalog(self):
        response = self.detail()
        self.assertContains(response, "سبد خرید شما خالی است")
        self.assertContains(response, "ادامه خرید")

    def test_cart_images_are_prefetched_without_extra_queries(self):
        self.add(quantity=1)
        response = self.detail()
        with self.assertNumQueries(0):
            for line in response.context["lines"]:
                line.product.display_image

    def test_guest_with_items_sees_the_checkout_entry_point(self):
        self.add(quantity=1)
        response = self.detail()
        checkout_url = reverse("orders:checkout")
        login_url = reverse("accounts:login")
        self.assertContains(response, "ادامه فرآیند خرید")
        self.assertContains(response, f'{login_url}?next={checkout_url}')

    def test_guest_with_an_empty_cart_sees_no_checkout_entry_point(self):
        response = self.detail()
        self.assertNotContains(response, "ادامه فرآیند خرید")

    def test_guest_with_only_unavailable_items_sees_no_checkout_entry_point(self):
        self.add(quantity=1)
        self.product.is_active = False
        self.product.save()
        response = self.detail()
        self.assertNotContains(response, "ادامه فرآیند خرید")

    def test_authenticated_user_goes_straight_to_checkout(self):
        self.client.force_login(make_user(phone="09120000100"))
        self.add(quantity=1)
        response = self.detail()
        checkout_url = reverse("orders:checkout")
        login_url = reverse("accounts:login")
        self.assertContains(response, "ادامه فرآیند خرید")
        self.assertContains(response, f'href="{checkout_url}"')
        self.assertNotContains(response, f"{login_url}?next=")

    def test_guest_cart_survives_login_and_can_checkout(self):
        second = make_product(title="محصول دوم مهمان")
        supplier = make_supplier(name="تأمین‌کننده دوم مهمان")
        make_supply(second, supplier)
        self.add(quantity=2)
        self.add(product=second, quantity=1)
        login_with_otp(self.client, "09120000101", follow=False)
        self.assertIn("_auth_user_id", self.client.session)
        self.assertTrue(
            CartItem.objects.filter(
                cart__user__phone="09120000101", product=self.product
            ).exists()
        )
        self.assertTrue(
            CartItem.objects.filter(
                cart__user__phone="09120000101", product=second
            ).exists()
        )
        self.assertIsNone(self.client.session.get(CART_SESSION_KEY))
        response = self.client.get(reverse("orders:checkout"))
        print("CHECKOUT REDIRECT:", response.status_code, response.get("Location"))
        print("CHECKOUT MESSAGES:", list(response.wsgi_request._messages))
        self.assertEqual(response.status_code, 200)


class CartAdminTest(CartTestCase):
    """The debug-oriented cart admin renders."""

    def setUp(self):
        super().setUp()
        self.client.force_login(
            User.objects.create_superuser(phone="09120000099", password="test-pass-123")
        )
        cart = Cart.objects.create(user=make_user(phone="09120000098"))
        CartItem.objects.create(cart=cart, product=self.product, quantity=2)

    def test_cart_changelist_renders(self):
        response = self.client.get(reverse("admin:cart_cart_changelist"))
        self.assertEqual(response.status_code, 200)

    def test_cart_item_changelist_renders_with_the_product(self):
        response = self.client.get(reverse("admin:cart_cartitem_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.product.title)