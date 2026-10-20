"""Tests for the supplier domain (Phase 3).

Same two-layer validation pattern as Phase 2:

* database constraints are the hard guarantee — tested with
  ``transaction.atomic()`` blocks around expected ``IntegrityError``s;
* ``Model.clean()`` is the friendly application layer with Persian
  messages — tested through ``full_clean()``.

No supplier-specific integration logic exists here by design; these tests
only pin the generic domain contract future integrations will write into.
"""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.urls import reverse

from apps.catalog.models import Category, Product
from apps.orders.models import Order, OrderItem

from .models import Supplier, SupplierProduct
from .services.pricing import get_effective_price
from .services.selection import get_effective_supplier_product

User = get_user_model()


def make_supplier(**kwargs):
    """Create a Supplier with sensible defaults."""
    defaults = {"name": "تأمین‌کننده تست"}
    defaults.update(kwargs)
    return Supplier.objects.create(**defaults)


def make_product(title="محصول تست", **kwargs):
    """Create a minimal catalog Product (title is the only required field)."""
    return Product.objects.create(title=title, **kwargs)


def make_supply(product, supplier, **kwargs):
    """Create a supply row (``SupplierProduct``) with Phase-4 friendly defaults.

    Default = an active, cheap, available channel, so each test only has to
    override the one field it is actually about.
    """
    defaults = {
        "supplier_cost": Decimal("500000"),
        "availability": SupplierProduct.Availability.AVAILABLE,
    }
    defaults.update(kwargs)
    return SupplierProduct.objects.create(product=product, supplier=supplier, **defaults)


class SupplierModelTest(TestCase):
    """Supplier: creation, slug behaviour, defaults and ordering."""

    def test_creation_with_defaults(self):
        supplier = make_supplier()
        self.assertEqual(supplier.name, "تأمین‌کننده تست")
        self.assertTrue(supplier.is_active)
        self.assertEqual(supplier.description, "")
        self.assertIsNotNone(supplier.slug)
        self.assertIsNotNone(supplier.created_at)
        self.assertIsNotNone(supplier.updated_at)

    def test_str_returns_name(self):
        self.assertEqual(str(make_supplier(name="تأمین‌کننده الف")), "تأمین‌کننده الف")

    def test_persian_slug_is_generated(self):
        supplier = make_supplier(name="تأمین‌کننده تهران")
        self.assertIn("\u062a", supplier.slug)  # Persian letter kept (unicode slug)

    def test_duplicate_name_gets_unique_slug_suffix(self):
        first = make_supplier(name="تأمین‌کننده مشترک")
        second = make_supplier(name="تأمین‌کننده مشترک")
        self.assertNotEqual(first.slug, second.slug)
        self.assertEqual(second.slug, f"{first.slug}-2")

    def test_slug_stays_stable_after_name_change(self):
        supplier = make_supplier(name="نام اول")
        old_slug = supplier.slug
        supplier.name = "نام کاملاً جدید"
        supplier.save()
        supplier.refresh_from_db()
        self.assertEqual(supplier.slug, old_slug)

    def test_ordering_by_name(self):
        make_supplier(name="ب")
        make_supplier(name="الف")
        self.assertEqual(
            list(Supplier.objects.values_list("name", flat=True)), ["الف", "ب"]
        )

    def test_two_suppliers_with_same_slug_rejected(self):
        make_supplier(name="سازنده یکتا")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Supplier.objects.create(
                    name="سازنده یکتا", slug=Supplier.objects.first().slug
                )


class SupplierProductModelTest(TestCase):
    """The Product ↔ Supplier link: uniqueness, identifiers and defaults."""

    def setUp(self):
        self.supplier = make_supplier(name="تأمین‌کننده اصلی")
        self.product = make_product()

    def test_creation_with_defaults(self):
        sp = SupplierProduct.objects.create(
            product=self.product, supplier=self.supplier
        )
        self.assertEqual(
            sp.availability, SupplierProduct.Availability.AVAILABLE
        )
        self.assertTrue(sp.is_active)
        self.assertEqual(sp.external_id, "")
        self.assertIsNone(sp.supplier_cost)
        self.assertIsNone(sp.min_selling_price)
        self.assertIsNone(sp.max_selling_price)
        self.assertIsNotNone(sp.created_at)
        self.assertIsNotNone(sp.updated_at)

    def test_str_contains_product_and_supplier(self):
        sp = SupplierProduct.objects.create(
            product=self.product, supplier=self.supplier
        )
        self.assertEqual(str(sp), f"{self.product} — {self.supplier}")

    def test_availability_choices_contract(self):
        """Pins the values future integrations (e.g. Telegram parser) write."""
        self.assertEqual(
            SupplierProduct.Availability.AVAILABLE, "available"
        )
        self.assertEqual(
            SupplierProduct.Availability.OUT_OF_STOCK, "out_of_stock"
        )

    def test_unique_supplier_product_pair_at_database_level(self):
        SupplierProduct.objects.create(product=self.product, supplier=self.supplier)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SupplierProduct.objects.create(
                    product=self.product, supplier=self.supplier
                )

    def test_multiple_suppliers_can_supply_one_product(self):
        other = make_supplier(name="تأمین‌کننده دوم")
        SupplierProduct.objects.create(product=self.product, supplier=self.supplier)
        SupplierProduct.objects.create(product=self.product, supplier=other)
        self.assertEqual(self.product.supplier_products.count(), 2)
        self.assertEqual(self.supplier.supplier_products.count(), 1)
        # Logical M2M through SupplierProduct:
        supplier_names = {
            sp.supplier.name for sp in self.product.supplier_products.all()
        }
        self.assertEqual(supplier_names, {"تأمین‌کننده اصلی", "تأمین‌کننده دوم"})

    def test_external_id_unique_within_one_supplier(self):
        SupplierProduct.objects.create(
            product=self.product, supplier=self.supplier, external_id="SKU-100"
        )
        other_product = make_product(title="محصول دیگر")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SupplierProduct.objects.create(
                    product=other_product, supplier=self.supplier, external_id="SKU-100"
                )

    def test_same_external_id_across_different_suppliers_allowed(self):
        other = make_supplier(name="تأمین‌کننده دوم")
        SupplierProduct.objects.create(
            product=self.product, supplier=self.supplier, external_id="SKU-100"
        )
        SupplierProduct.objects.create(
            product=self.product, supplier=other, external_id="SKU-100"
        )
        self.assertEqual(
            SupplierProduct.objects.filter(external_id="SKU-100").count(), 2
        )

    def test_empty_external_id_can_repeat(self):
        """A supplier without identifiers may have many blank rows."""
        SupplierProduct.objects.create(
            product=self.product, supplier=self.supplier, external_id=""
        )
        other_product = make_product(title="محصول دوم")
        SupplierProduct.objects.create(
            product=other_product, supplier=self.supplier, external_id=""
        )
        self.assertEqual(self.supplier.supplier_products.count(), 2)

    def test_ordering_by_product_then_supplier(self):
        product_a = self.product
        product_b = make_product(title="محصول بعدی")
        supplier_a = self.supplier  # "تأمین‌کننده اصلی" — ordered before "ب"
        supplier_b = make_supplier(name="ب")
        third = SupplierProduct.objects.create(product=product_b, supplier=supplier_b)
        second = SupplierProduct.objects.create(product=product_b, supplier=supplier_a)
        first = SupplierProduct.objects.create(product=product_a, supplier=supplier_b)
        self.assertEqual(list(SupplierProduct.objects.all()), [first, second, third])


class SupplierPricingValidationTest(TestCase):
    """Two-layer pricing validation: DB constraints + Persian Model.clean()."""

    def setUp(self):
        self.supplier = make_supplier()
        self.product = make_product()

    def _make(self, **kwargs):
        kwargs.setdefault("product", self.product)
        kwargs.setdefault("supplier", self.supplier)
        return SupplierProduct(**kwargs)

    def test_all_null_combinations_are_valid(self):
        """Both NULL, cost only, min only, max only, min<=max, min==max."""
        cases = [
            {},
            {"supplier_cost": Decimal("1000000")},
            {"min_selling_price": Decimal("1200000")},
            {"max_selling_price": Decimal("1300000")},
            {
                "min_selling_price": Decimal("1200000"),
                "max_selling_price": Decimal("1300000"),
            },
            {
                "min_selling_price": Decimal("1200000"),
                "max_selling_price": Decimal("1200000"),
            },
        ]
        for i, case in enumerate(cases):
            with self.subTest(case=i):
                sp = self._make(product=make_product(title=f"محصول تست {i}"), **case)
                sp.full_clean()  # application layer accepts
                sp.save()  # database layer accepts

    def test_negative_cost_rejected_by_database(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make(supplier_cost=Decimal("-1")).save()

    def test_negative_min_price_rejected_by_database(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make(min_selling_price=Decimal("-5")).save()

    def test_negative_max_price_rejected_by_database(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make(max_selling_price=Decimal("-5")).save()

    def test_min_greater_than_max_rejected_by_database(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make(
                    min_selling_price=Decimal("2000000"),
                    max_selling_price=Decimal("1000000"),
                ).save()

    def test_clean_rejects_negative_cost_with_persian_message(self):
        sp = self._make(supplier_cost=Decimal("-1"))
        with self.assertRaises(ValidationError) as ctx:
            sp.full_clean()
        self.assertIn("منفی", ctx.exception.message_dict["supplier_cost"][0])

    def test_clean_rejects_min_greater_than_max_with_persian_message(self):
        sp = self._make(
            min_selling_price=Decimal("2000000"),
            max_selling_price=Decimal("1000000"),
        )
        with self.assertRaises(ValidationError) as ctx:
            sp.full_clean()
        self.assertIn("حداقل قیمت فروش", ctx.exception.message_dict["min_selling_price"][0])

    def test_save_does_not_run_model_clean(self):
        """``save()`` bypasses ``clean()`` — the DB constraint is the guarantee.

        ``clean()`` would raise ``ValidationError`` here; plain ``save()``
        must instead hit the database CHECK and raise ``IntegrityError``.
        """
        sp = self._make(
            min_selling_price=Decimal("2000000"),
            max_selling_price=Decimal("1000000"),
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                sp.save()


class FKBehaviorTest(TestCase):
    """CASCADE on both FKs: deleting Product or Supplier cascades to
    SupplierProduct rows. Both FKs are PROTECT in the old code, so these
    tests pin the new CASCADE behavior instead."""

    def setUp(self):
        self.supplier = make_supplier()
        self.product = make_product()
        make_supply(self.product, self.supplier)

    def test_deleting_product_cascades_to_supplier_products(self):
        product_pk = self.product.pk
        self.product.delete()
        self.assertFalse(
            SupplierProduct.objects.filter(product_id=product_pk).exists()
        )
        self.assertTrue(Supplier.objects.filter(pk=self.supplier.pk).exists())

    def test_deleting_supplier_cascades_to_supplier_products(self):
        supplier_pk = self.supplier.pk
        self.supplier.delete()
        self.assertFalse(
            SupplierProduct.objects.filter(supplier_id=supplier_pk).exists()
        )
        self.assertTrue(Product.objects.filter(pk=self.product.pk).exists())

    def test_delete_product_with_multiple_suppliers(self):
        supplier_a = make_supplier(name="تأمین‌کننده آ")
        supplier_b = make_supplier(name="تأمین‌کننده ب")
        make_supply(self.product, supplier_a)
        make_supply(self.product, supplier_b)
        product_pk = self.product.pk
        self.product.delete()
        self.assertFalse(
            SupplierProduct.objects.filter(product_id=product_pk).exists()
        )
        self.assertTrue(Supplier.objects.filter(pk=supplier_a.pk).exists())
        self.assertTrue(Supplier.objects.filter(pk=supplier_b.pk).exists())

    def test_delete_supplier_with_multiple_products(self):
        product_a = make_product(title="محصول آ")
        product_b = make_product(title="محصول ب")
        make_supply(product_a, self.supplier)
        make_supply(product_b, self.supplier)
        supplier_pk = self.supplier.pk
        self.supplier.delete()
        self.assertFalse(
            SupplierProduct.objects.filter(supplier_id=supplier_pk).exists()
        )
        self.assertTrue(Product.objects.filter(pk=product_a.pk).exists())
        self.assertTrue(Product.objects.filter(pk=product_b.pk).exists())


class SupplierAdminTest(TestCase):
    """Admin smoke tests: pages render and both inline directions exist."""

    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            phone="09120000000", password="test-pass-123"
        )
        self.client.force_login(self.admin_user)
        self.supplier = make_supplier(name="تأمین‌کننده ادمین")
        self.product = make_product(title="محصول ادمین")
        SupplierProduct.objects.create(
            product=self.product,
            supplier=self.supplier,
            supplier_cost=Decimal("1000000"),
        )

    def test_supplier_changelist_renders(self):
        response = self.client.get(reverse("admin:suppliers_supplier_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "تأمین‌کننده ادمین")

    def test_product_changelist_renders_with_supply_inline(self):
        response = self.client.get(reverse("admin:catalog_product_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "محصول ادمین")

    def test_supplier_add_view_renders_inline(self):
        response = self.client.get(reverse("admin:suppliers_supplier_add"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "تأمین محصولات")  # inline heading

    def test_inlines_are_registered(self):
        from apps.catalog.admin import ProductAdmin
        from apps.suppliers.admin import SupplierAdmin, SupplierProductInline
        from apps.suppliers.admin import ProductSupplyInline

        self.assertIn(SupplierProductInline, SupplierAdmin.inlines)
        self.assertIn(ProductSupplyInline, ProductAdmin.inlines)


class SupplierSelectionTest(TestCase):
    """Phase 4 — which supply channel wins for one product."""

    def setUp(self):
        self.product = make_product(title="محصول انتخاب تأمین‌کننده")
        self.supplier = make_supplier(name="تأمین‌کننده اصلی")

    # --- no usable channel -------------------------------------------------

    def test_no_supply_rows_returns_none(self):
        self.assertIsNone(get_effective_supplier_product(self.product))

    def test_single_available_row_is_selected(self):
        supply = make_supply(self.product, self.supplier)
        self.assertEqual(get_effective_supplier_product(self.product), supply)

    def test_rows_of_other_products_are_not_considered(self):
        other_product = make_product(title="محصول دیگر")
        make_supply(other_product, self.supplier, supplier_cost=Decimal("10000"))
        self.assertIsNone(get_effective_supplier_product(self.product))

    # --- filtering: inactive supplier, inactive row, out of stock ----------

    def test_inactive_supplier_is_ignored(self):
        supplier = make_supplier(name="تأمین‌کننده غیرفعال", is_active=False)
        make_supply(self.product, supplier)
        self.assertIsNone(get_effective_supplier_product(self.product))

    def test_inactive_supply_row_is_ignored(self):
        make_supply(self.product, self.supplier, is_active=False)
        self.assertIsNone(get_effective_supplier_product(self.product))

    def test_out_of_stock_row_is_ignored(self):
        make_supply(
            self.product,
            self.supplier,
            availability=SupplierProduct.Availability.OUT_OF_STOCK,
        )
        self.assertIsNone(get_effective_supplier_product(self.product))

    def test_all_rows_out_of_stock_returns_none(self):
        for name in ("الف", "ب", "ج"):
            supplier = make_supplier(name=f"تأمین‌کننده {name}")
            make_supply(
                self.product,
                supplier,
                supplier_cost=Decimal("100000"),
                availability=SupplierProduct.Availability.OUT_OF_STOCK,
            )
        self.assertIsNone(get_effective_supplier_product(self.product))

    def test_cheaper_out_of_stock_row_does_not_win(self):
        cheap = make_supplier(name="ارزان اما ناموجود", priority=99)
        make_supply(
            self.product,
            cheap,
            supplier_cost=Decimal("100000"),
            availability=SupplierProduct.Availability.OUT_OF_STOCK,
        )
        available = make_supplier(name="موجود")
        chosen = make_supply(self.product, available, supplier_cost=Decimal("900000"))
        self.assertEqual(get_effective_supplier_product(self.product), chosen)

    # --- priority then supplier_cost ---------------------------------------

    def test_higher_priority_wins_even_when_more_expensive(self):
        low = make_supplier(name="اولویت پایین", priority=0)
        make_supply(self.product, low, supplier_cost=Decimal("100000"))
        high = make_supplier(name="اولویت بالا", priority=5)
        chosen = make_supply(self.product, high, supplier_cost=Decimal("900000"))
        self.assertEqual(get_effective_supplier_product(self.product), chosen)

    def test_inactive_supplier_with_highest_priority_is_ignored(self):
        inactive = make_supplier(
            name="اولویت بالا اما غیرفعال", priority=99, is_active=False
        )
        make_supply(self.product, inactive, supplier_cost=Decimal("10000"))
        active = make_supplier(name="فعال", priority=0)
        chosen = make_supply(self.product, active, supplier_cost=Decimal("900000"))
        self.assertEqual(get_effective_supplier_product(self.product), chosen)

    def test_equal_priority_prefers_lower_cost(self):
        expensive = make_supplier(name="گران", priority=3)
        make_supply(self.product, expensive, supplier_cost=Decimal("900000"))
        cheaper = make_supplier(name="ارزان", priority=3)
        chosen = make_supply(self.product, cheaper, supplier_cost=Decimal("450000"))
        self.assertEqual(get_effective_supplier_product(self.product), chosen)

    def test_inactive_supply_row_does_not_win_by_being_cheaper(self):
        inactive = make_supplier(name="ارزان اما غیرفعال")
        make_supply(
            self.product, inactive, supplier_cost=Decimal("10000"), is_active=False
        )
        chosen = make_supply(
            self.product, self.supplier, supplier_cost=Decimal("900000")
        )
        self.assertEqual(get_effective_supplier_product(self.product), chosen)

    def test_unknown_cost_never_beats_a_known_cost(self):
        unknown = make_supplier(name="هزینه نامعلوم")
        make_supply(self.product, unknown, supplier_cost=None)
        known = make_supplier(name="هزینه معلوم")
        chosen = make_supply(self.product, known, supplier_cost=Decimal("900000"))
        self.assertEqual(get_effective_supplier_product(self.product), chosen)

    def test_complete_tie_is_deterministic(self):
        first = make_supplier(name="تأمین‌کننده الف")
        second = make_supplier(name="تأمین‌کننده ب")
        first_supply = make_supply(
            self.product, first, supplier_cost=Decimal("100000")
        )
        make_supply(self.product, second, supplier_cost=Decimal("100000"))
        self.assertEqual(get_effective_supplier_product(self.product), first_supply)

    # --- read-only + query efficiency --------------------------------------

    def test_selection_uses_one_query_and_select_related(self):
        make_supply(self.product, self.supplier)
        with self.assertNumQueries(1):
            supply = get_effective_supplier_product(self.product)
            self.assertEqual(supply.supplier.name, "تأمین‌کننده اصلی")  # joined
            self.assertEqual(supply.product.title, "محصول انتخاب تأمین‌کننده")

    def test_selection_never_writes_to_the_database(self):
        make_supply(self.product, self.supplier)
        before = Product.objects.get(pk=self.product.pk)
        get_effective_supplier_product(self.product)
        after = Product.objects.get(pk=self.product.pk)
        self.assertEqual(after.selling_price, before.selling_price)
        self.assertEqual(after.updated_at, before.updated_at)


class EffectivePricingTest(TestCase):
    """Phase 4 — clamping our own price into the supplier's announced window."""

    def setUp(self):
        self.product = make_product(
            title="محصول قیمت مؤثر", selling_price=Decimal("1000000")
        )
        self.supplier = make_supplier(name="تأمین‌کننده قیمت")

    def _supply(self, **kwargs):
        """Supply row for ``self.supplier`` with only the range overridden."""
        return make_supply(self.product, self.supplier, **kwargs)

    # --- the three clamping cases ------------------------------------------

    def test_price_inside_the_window_is_kept(self):
        self._supply(
            min_selling_price=Decimal("900000"),
            max_selling_price=Decimal("1200000"),
        )
        self.assertEqual(get_effective_price(self.product), Decimal("1000000"))

    def test_price_below_the_window_is_raised_to_minimum(self):
        self._supply(
            min_selling_price=Decimal("1500000"),
            max_selling_price=Decimal("2000000"),
        )
        self.assertEqual(get_effective_price(self.product), Decimal("1500000"))

    def test_price_above_the_window_is_capped_to_maximum(self):
        self._supply(
            min_selling_price=Decimal("500000"),
            max_selling_price=Decimal("800000"),
        )
        self.assertEqual(get_effective_price(self.product), Decimal("800000"))

    # --- open windows (NULL bounds) ----------------------------------------





    def test_open_window_on_both_sides_does_not_clamp(self):
        self._supply(min_selling_price=None, max_selling_price=None)
        self.assertEqual(get_effective_price(self.product), Decimal("1000000"))

    def test_missing_maximum_leaves_the_price_alone(self):
        self._supply(min_selling_price=Decimal("500000"), max_selling_price=None)
        self.assertEqual(get_effective_price(self.product), Decimal("1000000"))

    def test_missing_minimum_leaves_the_price_alone(self):
        self._supply(min_selling_price=None, max_selling_price=Decimal("2000000"))
        self.assertEqual(get_effective_price(self.product), Decimal("1000000"))

    # --- undefined product price (section 11) ------------------------------

    def test_missing_price_returns_none_without_supplier(self):
        product = make_product(title="محصول بی‌قیمت")
        self.assertIsNone(get_effective_price(product))

    def test_missing_price_returns_none_even_with_a_valid_supplier(self):
        product = make_product(title="محصول بی‌قیمت با تأمین‌کننده")
        make_supply(
            product,
            self.supplier,
            min_selling_price=Decimal("500"),
            max_selling_price=Decimal("900"),
        )
        self.assertIsNone(get_effective_price(product))

    # --- no usable supplier ------------------------------------------------

    def test_no_valid_supplier_returns_the_product_price(self):
        self.assertEqual(get_effective_price(self.product), Decimal("1000000"))

    def test_out_of_stock_supplier_is_ignored(self):
        self._supply(
            availability=SupplierProduct.Availability.OUT_OF_STOCK,
            min_selling_price=Decimal("5000000"),
        )
        self.assertEqual(get_effective_price(self.product), Decimal("1000000"))

    def test_inactive_supplier_is_ignored(self):
        inactive = make_supplier(name="تأمین‌کننده غیرفعال قیمت", is_active=False)
        make_supply(
            self.product,
            inactive,
            min_selling_price=Decimal("5000000"),
        )
        self.assertEqual(get_effective_price(self.product), Decimal("1000000"))

    # --- interaction with the product's own pricing -------------------------

    def test_discount_price_is_what_gets_clamped(self):
        product = make_product(
            title="محصول تخفیف‌دار",
            selling_price=Decimal("2000000"),
            discount_price=Decimal("700000"),
        )
        make_supply(
            product,
            self.supplier,
            min_selling_price=Decimal("900000"),
            max_selling_price=None,
        )
        self.assertEqual(get_effective_price(product), Decimal("900000"))

    def test_explicit_supply_row_skips_the_selection_query(self):
        supply = self._supply(min_selling_price=Decimal("1500000"))
        with self.assertNumQueries(0):
            self.assertEqual(
                get_effective_price(self.product, supply), Decimal("1500000")
            )

    def test_effective_price_is_never_persisted(self):
        self._supply(
            min_selling_price=Decimal("5000000"),
            max_selling_price=Decimal("6000000"),
        )
        self.assertEqual(get_effective_price(self.product), Decimal("5000000"))
        self.product.refresh_from_db()
        self.assertEqual(self.product.selling_price, Decimal("1000000"))
        self.assertIsNone(self.product.discount_price)
        self.assertEqual(self.product.final_price, Decimal("1000000"))


class SupplierPriorityTest(TestCase):
    """Phase 4 — ``Supplier.priority`` field contract and admin exposure."""

    def test_priority_defaults_to_zero(self):
        self.assertEqual(make_supplier().priority, 0)

    def test_priority_accepts_larger_and_negative_values(self):
        self.assertEqual(make_supplier(name="بالا", priority=10).priority, 10)
        self.assertEqual(make_supplier(name="پایین", priority=-1).priority, -1)

    def test_priority_does_not_change_the_default_ordering(self):
        """Meta.ordering stays alphabetical; priority is selection-only."""
        make_supplier(name="ب", priority=10)
        make_supplier(name="الف", priority=0)
        names = list(
            Supplier.objects.filter(name__in=["الف", "ب"])
            .values_list("name", flat=True)
        )
        self.assertEqual(names, ["الف", "ب"])

    def test_priority_is_exposed_and_editable_in_admin(self):
        from apps.suppliers.admin import SupplierAdmin

        self.assertIn("priority", SupplierAdmin.list_display)
        self.assertIn("priority", SupplierAdmin.list_editable)
        self.assertNotEqual(SupplierAdmin.list_display[0], "priority")


    def test_admin_change_list_renders_priority_column(self):
        admin_user = User.objects.create_superuser(
            phone="09120000002", password="test-pass-123"
        )
        self.client.force_login(admin_user)
        make_supplier(name="تأمین‌کننده اولویت‌دار", priority=7)
        response = self.client.get(reverse("admin:suppliers_supplier_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "اولویت")





class TestOrderPreservation(TestCase):
    """Orders and OrderItems must survive product/supplier deletion; FKs go NULL."""

    def setUp(self):
        admin_user = User.objects.create_superuser(
            phone='09120000001', password='test-pass'
        )
        self.order = Order.objects.create(
            user=admin_user,
            number='ORD-20260920-00001',
            full_name='آزمایشی',
            phone='09120000000',
            province='تهران',
            city='تهران',
            address='خیابان آزمایشی',
            items_total=Decimal('2000000'),
            total_price=Decimal('2000000'),
        )
        self.product = make_product(title='محصول حذف‌شده')
        self.supplier = make_supplier(name='تأمین‌کننده حذف‌شده')
        self.order_item = OrderItem.objects.create(
            order=self.order,
            product=self.product,
            supplier=self.supplier,
            product_title=self.product.title,
            product_slug=self.product.slug,
            supplier_name=self.supplier.name,
            unit_price=Decimal('500000'),
            quantity=Decimal('2'),
            purchase_price=Decimal('500000'),
            line_total=Decimal('1000000'),
        )

    def test_order_preserved_after_product_delete(self):
        self.product.delete()
        self.order.refresh_from_db()
        self.assertTrue(Order.objects.filter(pk=self.order.pk).exists())
        self.order_item.refresh_from_db()
        self.assertIsNone(self.order_item.product_id)
        self.assertEqual(self.order_item.product_title, self.product.title)

    def test_order_preserved_after_supplier_delete(self):
        self.supplier.delete()
        self.order.refresh_from_db()
        self.assertTrue(Order.objects.filter(pk=self.order.pk).exists())
        self.order_item.refresh_from_db()
        self.assertIsNone(self.order_item.supplier_id)
        self.assertEqual(self.order_item.supplier_name, self.supplier.name)

    def test_order_item_fks_are_null_after_delete(self):
        self.product.delete()
        self.order_item.refresh_from_db()
        self.assertIsNone(self.order_item.product_id)
        self.supplier.delete()
        self.order_item.refresh_from_db()
        self.assertIsNone(self.order_item.supplier_id)


class TestAdminDeletion(TestCase):
    """Standard Admin GET confirm -> POST delete flow (no custom override)."""

    def _login(self):
        self.admin_user = User.objects.create_superuser(
            phone='09120000000', password='test-pass-123'
        )
        self.client.force_login(self.admin_user)

    def test_delete_product_via_admin_confirm_then_delete(self):
        self._login()
        product = make_product(title='محصول حذف‌شوند')
        response = self.client.get(
            reverse('admin:catalog_product_delete', args=[product.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'حذف')
        self.assertTrue(Product.objects.filter(pk=product.pk).exists())
        response = self.client.post(
            reverse('admin:catalog_product_delete', args=[product.pk]),
            {'post': '1', 'action': 'delete'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Product.objects.filter(pk=product.pk).exists())
        self.assertFalse(
            SupplierProduct.objects.filter(product=product).exists()
        )

    def test_delete_supplier_via_admin_confirm_then_delete(self):
        self._login()
        supplier = make_supplier(name='تأمین‌کننده حذف‌شوند')
        response = self.client.get(
            reverse('admin:suppliers_supplier_delete', args=[supplier.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'حذف')
        self.assertTrue(Supplier.objects.filter(pk=supplier.pk).exists())
        response = self.client.post(
            reverse('admin:suppliers_supplier_delete', args=[supplier.pk]),
            {'post': '1', 'action': 'delete'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Supplier.objects.filter(pk=supplier.pk).exists())
        self.assertFalse(
            SupplierProduct.objects.filter(supplier=supplier).exists()
        )


class TestBulkDeletion(TestCase):
    """Django Admin bulk-delete checkboxes: cascades to selected rows."""

    def setUp(self):
        self.supplier = make_supplier()
        self.other_supplier = make_supplier(name='تأمین‌کننده دیگر')
        self.product_a = make_product(title='محصول آ')
        self.product_b = make_product(title='محصول ب')
        make_supply(self.product_a, self.supplier)
        make_supply(self.product_b, self.supplier)

    def _login(self):
        self.admin_user = User.objects.create_superuser(
            phone='09120000000', password='test-pass-123'
        )
        self.client.force_login(self.admin_user)

    def test_bulk_delete_products_cascades_to_supplier_products(self):
        self._login()
        url = reverse('admin:catalog_product_changelist')
        response = self.client.post(
            url,
            {
                'action': 'delete_selected',
                'select_across': '1',
                '_selected_action': [self.product_a.pk, self.product_b.pk],
            },
        )
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            url,
            {
                'action': 'delete_selected',
                'select_across': '1',
                '_selected_action': [self.product_a.pk, self.product_b.pk],
                'post': 'yes',
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            Product.objects.filter(pk__in=[self.product_a.pk, self.product_b.pk]).exists()
        )
        self.assertFalse(
            SupplierProduct.objects.filter(
                product__in=[self.product_a, self.product_b]
            ).exists()
        )
        self.assertTrue(Supplier.objects.filter(pk=self.supplier.pk).exists())
        self.assertTrue(
            Supplier.objects.filter(pk=self.other_supplier.pk).exists()
        )

    def test_bulk_delete_suppliers_cascades_to_supplier_rows(self):
        self._login()
        url = reverse('admin:suppliers_supplier_changelist')
        response = self.client.post(
            url,
            {
                'action': 'delete_selected',
                'select_across': '1',
                '_selected_action': [self.supplier.pk],
            },
        )
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            url,
            {
                'action': 'delete_selected',
                '_selected_action': [self.supplier.pk],
                'post': 'yes',
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Supplier.objects.filter(pk=self.supplier.pk).exists())
        self.assertFalse(
            SupplierProduct.objects.filter(supplier=self.supplier).exists()
        )
        self.assertTrue(Supplier.objects.filter(pk=self.other_supplier.pk).exists())
        self.assertTrue(Product.objects.filter(pk=self.product_a.pk).exists())


class TestRelationshipPreservation(TestCase):
    """Category and other unrelated relations survive product/supplier deletion."""

    def setUp(self):
        self.category = Category.objects.create(name='دسته‌بندی آزمایشی')
        self.product = make_product(title='محصول حذف‌شده')
        self.supplier = make_supplier(name='تأمین‌کننده حذف‌شده')
        admin_user2 = User.objects.create_superuser(
            phone='09120000002', password='test-pass'
        )
        self.order = Order.objects.create(
            user=admin_user2,
            number='ORD-20260920-00002',
            full_name='آزمایشی',
            phone='09120000000',
            province='تهران',
            city='تهران',
            address='خیابان آزمایشی',
            items_total=Decimal('1000000'),
            total_price=Decimal('1000000'),
        )
        OrderItem.objects.create(
            order=self.order,
            product=self.product,
            supplier=self.supplier,
            product_title=self.product.title,
            product_slug=self.product.slug,
            supplier_name=self.supplier.name,
            unit_price=Decimal('500000'),
            quantity=Decimal('2'),
            line_total=Decimal('1000000'),
        )
        self.product.category = self.category
        self.product.save()

    def test_category_preserved_after_product_delete(self):
        self.product.delete()
        self.assertTrue(Category.objects.filter(pk=self.category.pk).exists())


