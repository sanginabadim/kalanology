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

from apps.catalog.models import Product

from .models import Supplier, SupplierProduct

User = get_user_model()


def make_supplier(**kwargs):
    """Create a Supplier with sensible defaults."""
    defaults = {"name": "تأمین‌کننده تست"}
    defaults.update(kwargs)
    return Supplier.objects.create(**defaults)


def make_product(title="محصول تست", **kwargs):
    """Create a minimal catalog Product (title is the only required field)."""
    return Product.objects.create(title=title, **kwargs)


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
    """PROTECT on both FKs: supply/financial data is never silently deleted."""

    def setUp(self):
        self.supplier = make_supplier()
        self.product = make_product()
        SupplierProduct.objects.create(product=self.product, supplier=self.supplier)

    def test_deleting_product_with_supply_rows_is_protected(self):
        with self.assertRaises(ProtectedError):
            self.product.delete()

    def test_deleting_supplier_with_supply_rows_is_protected(self):
        with self.assertRaises(ProtectedError):
            self.supplier.delete()

    def test_deletion_works_after_supply_rows_are_removed(self):
        SupplierProduct.objects.all().delete()
        self.product.delete()  # no longer protected
        self.supplier.delete()
        self.assertFalse(Product.objects.exists())
        self.assertFalse(Supplier.objects.exists())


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


