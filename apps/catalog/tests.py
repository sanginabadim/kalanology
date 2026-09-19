"""Phase 2 tests — catalog models, validation layers, views and formatting."""

import re
import shutil
import tempfile
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from apps.core.templatetags.formatting import money, persian_digits
from apps.suppliers.models import Supplier, SupplierProduct
from apps.suppliers.tests import make_product, make_supply, make_supplier

from .models import Category, Product, ProductImage
from .utils import MAX_IMAGE_SIZE_BYTES, validate_image_size


def build_image_file(name="test.jpg"):
    """Build a tiny real image so extension/size validation passes."""
    buffer = BytesIO()
    Image.new("RGB", (12, 12), (20, 120, 200)).save(buffer, format="JPEG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/jpeg")


class TempMediaMixin:
    """Point MEDIA_ROOT at a temp folder so tests never write into media/."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._temp_media = tempfile.mkdtemp()
        cls._media_override = override_settings(MEDIA_ROOT=cls._temp_media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._temp_media, ignore_errors=True)
        super().tearDownClass()


class CategoryModelTest(TestCase):
    """Category creation, slugs, ordering and delete behaviour."""

    def test_creation_and_str(self):
        category = Category.objects.create(name="موبایل")
        self.assertEqual(str(category), "موبایل")
        self.assertTrue(category.is_active)
        self.assertEqual(category.sort_order, 0)
        self.assertIsNone(category.parent)

    def test_persian_slug_is_generated(self):
        category = Category.objects.create(name="موبایل")
        self.assertEqual(category.slug, "موبایل")

    def test_duplicate_names_get_unique_slugs(self):
        first = Category.objects.create(name="موبایل")
        second = Category.objects.create(name="موبایل")
        third = Category.objects.create(name="موبایل")
        self.assertEqual(first.slug, "موبایل")
        self.assertEqual(second.slug, "موبایل-2")
        self.assertEqual(third.slug, "موبایل-3")

    def test_slug_is_stable_after_rename(self):
        category = Category.objects.create(name="موبایل")
        category.name = "گوشی همراه"
        category.save()
        self.assertEqual(category.slug, "موبایل")

    def test_parent_and_children_relationship(self):
        parent = Category.objects.create(name="موبایل")
        child = Category.objects.create(name="سامسونگ", parent=parent)
        self.assertEqual(child.parent, parent)
        self.assertIn(child, parent.children.all())

    def test_ordering_uses_sort_order_then_name(self):
        Category.objects.create(name="ب", sort_order=2)
        Category.objects.create(name="الف", sort_order=1)
        self.assertEqual([c.name for c in Category.objects.all()], ["الف", "ب"])

    def test_parent_with_children_is_protected(self):
        parent = Category.objects.create(name="موبایل")
        Category.objects.create(name="سامسونگ", parent=parent)
        with self.assertRaises(ProtectedError):
            parent.delete()


class CategoryHierarchyValidationTest(TestCase):
    """Self-parent and cycle handling, including the documented limitation."""

    def test_clean_rejects_self_parent(self):
        category = Category.objects.create(name="موبایل")
        category.parent = category
        with self.assertRaises(ValidationError) as context:
            category.full_clean()
        self.assertIn("parent", context.exception.message_dict)

    def test_database_constraint_blocks_self_parent_through_orm(self):
        category = Category.objects.create(name="موبایل")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Category.objects.filter(pk=category.pk).update(parent_id=category.pk)

    def test_clean_rejects_multi_level_cycle(self):
        first = Category.objects.create(name="الف")
        second = Category.objects.create(name="ب", parent=first)
        third = Category.objects.create(name="ج", parent=second)

        first.parent = third
        with self.assertRaises(ValidationError) as context:
            first.full_clean()
        self.assertIn("parent", context.exception.message_dict)

    def test_orm_update_bypasses_cycle_validation(self):
        """Documented Phase 2 limitation: only the self-parent case is enforced.

        ``save()``/``update()`` never run ``clean()``, so a longer cycle written
        through the ORM is stored. The UI renders one level only, so visitors
        are unaffected.
        """
        first = Category.objects.create(name="الف")
        second = Category.objects.create(name="ب", parent=first)
        third = Category.objects.create(name="ج", parent=second)

        Category.objects.filter(pk=first.pk).update(parent_id=third.pk)
        first.refresh_from_db()
        self.assertEqual(first.parent_id, third.pk)


class ProductModelTest(TestCase):
    """Product creation, slugs, prices and relations."""

    def test_creation_defaults(self):
        product = Product.objects.create(title="گوشی")
        self.assertEqual(product.slug, "گوشی")
        self.assertTrue(product.is_active)
        self.assertFalse(product.is_featured)
        self.assertEqual(product.views_count, 0)
        self.assertTrue(product.auto_update_price)
        self.assertIsNone(product.selling_price)
        self.assertIsNone(product.category)

    def test_slug_is_unique_and_stable(self):
        Product.objects.create(title="گوشی")
        second = Product.objects.create(title="گوشی")
        self.assertEqual(second.slug, "گوشی-2")

        second.title = "گوشی جدید"
        second.save()
        self.assertEqual(second.slug, "گوشی-2")

    def test_category_relationship_is_optional(self):
        category = Category.objects.create(name="موبایل")
        product = Product.objects.create(title="گوشی", category=category)
        self.assertIn(product, category.products.all())

    def test_category_with_products_is_protected(self):
        category = Category.objects.create(name="موبایل")
        Product.objects.create(title="گوشی", category=category)
        with self.assertRaises(ProtectedError):
            category.delete()

    def test_prices_are_decimal_after_reload(self):
        Product.objects.create(title="گوشی", selling_price=Decimal("1500000"))
        product = Product.objects.get(slug="گوشی")
        self.assertIsInstance(product.selling_price, Decimal)

    def test_final_price_without_discount(self):
        product = Product.objects.create(title="گوشی", selling_price=Decimal("1500000"))
        self.assertFalse(product.has_discount)
        self.assertEqual(product.final_price, Decimal("1500000"))

    def test_final_price_with_discount(self):
        product = Product.objects.create(
            title="گوشی",
            selling_price=Decimal("1500000"),
            discount_price=Decimal("1200000"),
        )
        self.assertTrue(product.has_discount)
        self.assertEqual(product.final_price, Decimal("1200000"))

    def test_final_price_is_none_when_product_has_no_price(self):
        product = Product.objects.create(title="گوشی")
        self.assertIsNone(product.final_price)
        self.assertFalse(product.has_discount)


class ProductPricingValidationTest(TestCase):
    """Both layers: Model.clean() messages and the database constraints."""

    def build_product(self, **kwargs):
        kwargs.setdefault("slug", "محصول-تست")
        return Product(title="گوشی", **kwargs)

    def test_model_validation_rejects_discount_not_lower_than_price(self):
        product = self.build_product(
            selling_price=Decimal("100"), discount_price=Decimal("150")
        )
        with self.assertRaises(ValidationError) as context:
            product.full_clean()
        self.assertIn("discount_price", context.exception.message_dict)

    def test_model_validation_rejects_discount_without_selling_price(self):
        product = self.build_product(discount_price=Decimal("100"))
        with self.assertRaises(ValidationError) as context:
            product.full_clean()
        self.assertIn("discount_price", context.exception.message_dict)

    def test_model_validation_rejects_negative_prices(self):
        product = self.build_product(selling_price=Decimal("-5"))
        with self.assertRaises(ValidationError) as context:
            product.full_clean()
        self.assertIn("selling_price", context.exception.message_dict)

    def test_model_validation_accepts_valid_combinations(self):
        combos = [
            {},
            {"selling_price": Decimal("100")},
            {"selling_price": Decimal("100"), "discount_price": Decimal("80")},
        ]
        for index, combo in enumerate(combos):
            product = self.build_product(slug=f"محصول-{index}", **combo)
            product.full_clean()  # must not raise

    def test_save_does_not_run_model_clean(self):
        """Django never calls clean() from save(); the DB is the real guard."""
        product = self.build_product(
            selling_price=Decimal("100"), discount_price=Decimal("150")
        )
        with self.assertRaises(ValidationError):
            product.full_clean()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                product.save()

    def test_database_constraint_rejects_discount_higher_than_price(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Product.objects.create(
                    title="الف",
                    selling_price=Decimal("100"),
                    discount_price=Decimal("200"),
                )

    def test_database_constraint_rejects_discount_without_selling_price(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Product.objects.create(title="ب", discount_price=Decimal("50"))

    def test_database_constraint_rejects_negative_price(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Product.objects.create(title="ج", selling_price=Decimal("-1"))

    def test_database_constraint_allows_products_without_prices(self):
        product = Product.objects.create(title="د")
        product.refresh_from_db()
        self.assertIsNone(product.selling_price)
        self.assertIsNone(product.discount_price)


class ImageValidationTest(TestCase):
    """Field-level image validation: extension whitelist and size limit."""

    def test_size_validator_rejects_large_file(self):
        oversized = SimpleNamespace(size=MAX_IMAGE_SIZE_BYTES + 1)
        with self.assertRaises(ValidationError):
            validate_image_size(oversized)

    def test_size_validator_accepts_small_file(self):
        validate_image_size(SimpleNamespace(size=1024))  # must not raise

    def test_both_image_fields_have_extension_and_size_validators(self):
        fields = [
            Product._meta.get_field("main_image"),
            ProductImage._meta.get_field("image"),
        ]
        for field in fields:
            validator_names = [v.__class__.__name__ for v in field.validators]
            self.assertIn("FileExtensionValidator", validator_names)
            self.assertIn(validate_image_size, field.validators)

    def test_product_rejects_disallowed_extension(self):
        product = Product(
            title="گوشی",
            slug="گوشی-ناشناس",
            main_image=SimpleUploadedFile("evil.exe", b"not an image"),
        )
        with self.assertRaises(ValidationError) as context:
            product.full_clean()
        self.assertIn("main_image", context.exception.message_dict)

    def test_gallery_image_rejects_disallowed_extension(self):
        product = Product.objects.create(title="گوشی")
        image = ProductImage(
            product=product, image=SimpleUploadedFile("evil.exe", b"not an image")
        )
        with self.assertRaises(ValidationError) as context:
            image.full_clean()
        self.assertIn("image", context.exception.message_dict)

    def test_product_rejects_file_larger_than_limit(self):
        oversized = SimpleUploadedFile("big.jpg", b"x" * (MAX_IMAGE_SIZE_BYTES + 1))
        product = Product(title="گوشی", slug="گوشی-بزرگ", main_image=oversized)
        with self.assertRaises(ValidationError) as context:
            product.full_clean()
        self.assertIn("main_image", context.exception.message_dict)

    def test_valid_image_passes_validation(self):
        product = Product(
            title="گوشی", slug="گوشی-معتبر", main_image=build_image_file()
        )
        product.full_clean()  # must not raise


class ProductImageModelTest(TempMediaMixin, TestCase):
    """Gallery images: upload path, ordering, cascade delete and fallback."""

    def setUp(self):
        self.product = Product.objects.create(title="گوشی")

    def test_upload_path_is_date_based_and_anonymous(self):
        image = ProductImage.objects.create(
            product=self.product, image=build_image_file("عکس-اصلی.jpg")
        )
        self.assertTrue(image.image.name.startswith("products/gallery/"))
        self.assertNotIn("عکس", image.image.name)

    def test_images_are_ordered_by_sort_order(self):
        second = ProductImage.objects.create(
            product=self.product, image=build_image_file(), sort_order=2
        )
        first = ProductImage.objects.create(
            product=self.product, image=build_image_file(), sort_order=1
        )
        self.assertEqual(list(self.product.images.all()), [first, second])

    def test_images_are_deleted_with_their_product(self):
        ProductImage.objects.create(product=self.product, image=build_image_file())
        self.product.delete()
        self.assertFalse(ProductImage.objects.exists())

    def test_alt_text_and_active_defaults(self):
        image = ProductImage.objects.create(
            product=self.product, image=build_image_file()
        )
        self.assertEqual(image.alt_text, "")
        self.assertTrue(image.is_active)

    def test_display_image_falls_back_to_first_gallery_image(self):
        image = ProductImage.objects.create(
            product=self.product, image=build_image_file()
        )
        self.assertEqual(self.product.display_image, image.image)

    def test_display_image_is_none_without_any_image(self):
        self.assertIsNone(self.product.display_image)


class ProductListViewTest(TempMediaMixin, TestCase):
    """Product listing: active filter, ordering, pagination and empty state."""

    def setUp(self):
        self.active = Product.objects.create(
            title="محصول فعال", selling_price=Decimal("100")
        )
        self.inactive = Product.objects.create(
            title="محصول غیرفعال", is_active=False
        )

    def test_list_returns_200(self):
        response = self.client.get(reverse("catalog:product_list"))
        self.assertEqual(response.status_code, 200)

    def test_page_inherits_base_template_and_theme(self):
        response = self.client.get(reverse("catalog:product_list"))
        self.assertContains(response, 'dir="rtl"')
        self.assertContains(response, "data-bs-theme")
        self.assertContains(response, "theme-toggle")

    def test_only_active_products_are_listed(self):
        response = self.client.get(reverse("catalog:product_list"))
        self.assertContains(response, "محصول فعال")
        self.assertNotContains(response, "محصول غیرفعال")

    def test_featured_products_are_listed_first(self):
        featured = Product.objects.create(title="محصول ویژه", is_featured=True)
        response = self.client.get(reverse("catalog:product_list"))
        listed = list(response.context["page_obj"].object_list)
        self.assertEqual(listed[0], featured)

    def test_pagination_limits_page_size(self):
        Product.objects.all().delete()
        for index in range(15):
            Product.objects.create(title=f"کالای {index}")
        response = self.client.get(reverse("catalog:product_list"))
        self.assertEqual(len(response.context["page_obj"]), 12)
        self.assertTrue(response.context["page_obj"].has_next())

    def test_second_page_returns_remaining_products(self):
        Product.objects.all().delete()
        for index in range(15):
            Product.objects.create(title=f"کالای {index}")
        response = self.client.get(reverse("catalog:product_list"), {"page": 2})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["page_obj"]), 3)

    def test_invalid_page_falls_back_to_first_page(self):
        response = self.client.get(reverse("catalog:product_list"), {"page": "x"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].number, 1)

    def test_empty_state_message(self):
        Product.objects.all().delete()
        response = self.client.get(reverse("catalog:product_list"))
        self.assertContains(response, "هنوز محصولی برای نمایش وجود ندارد")


class ProductDetailViewTest(TempMediaMixin, TestCase):
    """Product detail: lookup, 404s, gallery, view counter and NULL price."""

    def setUp(self):
        self.category = Category.objects.create(name="موبایل")
        self.product = Product.objects.create(
            title="گوشی",
            slug="گوشی",
            category=self.category,
            selling_price=Decimal("100"),
        )

    def url(self):
        return reverse("catalog:product_detail", args=[self.product.slug])

    def test_detail_returns_200_and_shows_title(self):
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "گوشی")

    def test_persian_slug_is_reachable(self):
        product = Product.objects.create(title="یخچال ساید", slug="یخچال-ساید")
        response = self.client.get(
            reverse("catalog:product_detail", args=["یخچال-ساید"])
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["product"], product)

    def test_unknown_slug_returns_404(self):
        response = self.client.get(
            reverse("catalog:product_detail", args=["ناموجود"])
        )
        self.assertEqual(response.status_code, 404)

    def test_inactive_product_returns_404(self):
        Product.objects.filter(pk=self.product.pk).update(is_active=False)
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 404)

    def test_views_count_is_incremented(self):
        self.client.get(self.url())
        self.client.get(self.url())
        self.product.refresh_from_db()
        self.assertEqual(self.product.views_count, 2)

    def test_only_active_gallery_images_are_rendered(self):
        ProductImage.objects.create(
            product=self.product, image=build_image_file(), sort_order=1
        )
        ProductImage.objects.create(
            product=self.product, image=build_image_file(), is_active=False
        )
        response = self.client.get(self.url())
        self.assertEqual(len(response.context["product"].active_images), 1)

    def test_rendered_price_carries_no_currency_unit(self):
        # The detail page renders the *buyable* price, which needs an effective
        # supplier; give this product one at the approved setup level.
        make_supply(self.product, make_supplier(), supplier_cost=Decimal("80"))
        response = self.client.get(self.url())
        self.assertContains(response, "۱۰۰")
        self.assertNotContains(response, "تومان")
        self.assertNotContains(response, "ریال")

    def test_product_without_price_shows_placeholder_instead_of_zero(self):
        product = Product.objects.create(title="بدون قیمت", slug="بدون-قیمت")
        response = self.client.get(
            reverse("catalog:product_detail", args=[product.slug])
        )
        self.assertContains(response, "قیمت هنوز تعیین نشده")
        self.assertNotContains(response, 'class="price')


class ProductGalleryRenderTest(TempMediaMixin, TestCase):
    """Product detail gallery: tiles, selection state and the zoom Modal.

    The test client does not execute JavaScript, so these tests pin the
    server-rendered contract (markup, image URLs, order and attributes) that
    ``static/js/product-gallery.js`` relies on.
    """

    def setUp(self):
        self.category = Category.objects.create(name="موبایل")
        self.product = Product.objects.create(
            title="گوشی", slug="گوشی", category=self.category
        )

    def url(self):
        return reverse("catalog:product_detail", args=[self.product.slug])

    def gallery_html(self, *, reload_product=False):
        """Return the rendered product page as text."""
        if reload_product:
            self.product.refresh_from_db()
        return self.client.get(self.url()).content.decode()

    def set_main_image(self):
        """Attach a main image — the gallery contract differs without one."""
        self.product.main_image = build_image_file("main.jpg")
        self.product.save(update_fields=["main_image"])
        self.product.refresh_from_db()

    def add_gallery_image(self, *, sort_order=0, alt_text="", is_active=True):
        return ProductImage.objects.create(
            product=self.product,
            image=build_image_file(),
            alt_text=alt_text,
            sort_order=sort_order,
            is_active=is_active,
        )

    @staticmethod
    def tile(image_url, *, current=True, alt=None):
        """Regex for the ``<button data-gallery-thumb>`` tile wrapping a URL."""
        pattern = (
            r'<button[^>]*data-gallery-thumb[^>]*aria-current="%s"'
            r'[^>]*>\s*<img src="%s"'
        ) % ("true" if current else "false", re.escape(image_url))
        if alt is not None:
            pattern += r'[^>]*alt="%s"' % re.escape(alt)
        return pattern

    def test_product_without_images_keeps_placeholder_and_has_no_gallery(self):
        html = self.gallery_html()

        self.assertIn("product-card__placeholder--lg", html)
        self.assertNotIn("data-gallery-main", html)
        self.assertNotIn("data-gallery-thumb", html)
        self.assertNotIn('id="product-gallery-modal"', html)

    def test_main_image_only_renders_zoom_trigger_without_thumbnail_row(self):
        self.set_main_image()
        html = self.gallery_html()

        self.assertNotIn("product-card__placeholder--lg", html)
        self.assertRegex(
            html,
            r'data-gallery-main\s+src="%s"'
            % re.escape(self.product.main_image.url),
        )
        self.assertIn('id="product-gallery-modal"', html)
        # A single picture has nothing to switch to — today's behaviour stays.
        self.assertNotIn("data-gallery-thumb", html)

    def test_main_image_is_the_first_tile_and_starts_selected(self):
        self.set_main_image()
        first = self.add_gallery_image(sort_order=1)
        second = self.add_gallery_image(sort_order=2)
        html = self.gallery_html()

        self.assertIn("data-product-gallery", html)
        self.assertEqual(html.count("data-gallery-thumb"), 3)
        self.assertRegex(html, self.tile(self.product.main_image.url, current=True))
        self.assertRegex(html, self.tile(first.image.url, current=False))
        self.assertRegex(html, self.tile(second.image.url, current=False))
        # Exactly one tile is announced as the current picture.
        self.assertEqual(html.count('aria-current="true"'), 1)

        main_position = html.index(self.product.main_image.url)
        self.assertLess(main_position, html.index(first.image.url))
        self.assertLess(html.index(first.image.url), html.index(second.image.url))

    def test_gallery_without_main_image_selects_its_first_image(self):
        first = self.add_gallery_image(sort_order=1)
        second = self.add_gallery_image(sort_order=2)
        html = self.gallery_html(reload_product=True)

        self.assertEqual(html.count("data-gallery-thumb"), 2)
        # ``display_image`` falls back to the first active gallery image.
        self.assertRegex(
            html, r'data-gallery-main\s+src="%s"' % re.escape(first.image.url)
        )
        self.assertRegex(html, self.tile(first.image.url, current=True))
        self.assertRegex(html, self.tile(second.image.url, current=False))
        self.assertEqual(html.count('aria-current="true"'), 1)
        # Without a main image no "products/main/..." tile may be rendered.
        self.assertNotIn("products/main/", html)

    def test_inactive_gallery_images_are_not_rendered(self):
        active = self.add_gallery_image(sort_order=1)
        inactive = self.add_gallery_image(sort_order=0, is_active=False)
        html = self.gallery_html()

        # The inactive image sorts first, so only filtering can hide it.
        self.assertEqual(html.count("data-gallery-thumb"), 1)
        self.assertIn(active.image.url, html)
        self.assertNotIn(inactive.image.url, html)

    def test_thumbnails_follow_sort_order(self):
        late = self.add_gallery_image(sort_order=2)
        early = self.add_gallery_image(sort_order=1)
        html = self.gallery_html()

        self.assertLess(html.index(early.image.url), html.index(late.image.url))
        self.assertRegex(html, self.tile(early.image.url, current=True))
        self.assertRegex(html, self.tile(late.image.url, current=False))

    def test_thumbnails_are_buttons_carrying_accessibility_attributes(self):
        self.set_main_image()
        self.add_gallery_image(sort_order=1)
        html = self.gallery_html()

        self.assertEqual(
            html.count(
                '<button type="button" class="product-gallery__thumb" data-gallery-thumb'
            ),
            2,
        )
        self.assertIn('aria-label="نمایش تصویر اصلی گوشی"', html)
        self.assertIn('aria-label="نمایش تصویر ۱ گوشی"', html)
        # Interaction lives in static/js/product-gallery.js, never inline.
        self.assertNotIn("onclick", html)

    def test_zoom_modal_markup_and_accessibility(self):
        self.set_main_image()
        self.add_gallery_image(sort_order=1)
        html = self.gallery_html()

        self.assertRegex(html, r'<button[^>]*type="button"[^>]*data-bs-toggle="modal"')
        self.assertIn('data-bs-target="#product-gallery-modal"', html)
        self.assertIn('aria-label="نمایش تصویر بزرگ گوشی"', html)
        self.assertIn("product-gallery__hint", html)

        self.assertIn('id="product-gallery-modal"', html)
        self.assertIn('aria-labelledby="product-gallery-modal-title"', html)
        self.assertIn('id="product-gallery-modal-title"', html)
        self.assertIn('data-bs-dismiss="modal"', html)
        self.assertIn('aria-label="بستن"', html)
        self.assertRegex(
            html,
            r'id="product-gallery-modal-image"[^>]*\s+src="%s"'
            % re.escape(self.product.main_image.url),
        )

    def test_gallery_image_alt_text_is_used_when_provided(self):
        image = self.add_gallery_image(sort_order=1, alt_text="نمای پشت گوشی")
        html = self.gallery_html()

        self.assertRegex(
            html, self.tile(image.image.url, current=True, alt="نمای پشت گوشی")
        )

    def test_gallery_image_alt_text_falls_back_to_product_title(self):
        image = self.add_gallery_image(sort_order=1, alt_text="")
        html = self.gallery_html()

        self.assertRegex(html, self.tile(image.image.url, current=True, alt="گوشی"))

    def test_gallery_script_is_loaded_on_detail_only(self):
        detail_html = self.gallery_html()
        self.assertIn("js/product-gallery.js", detail_html)

        listing = self.client.get(reverse("catalog:product_list"))
        self.assertNotContains(listing, "product-gallery.js")


class ProductDetailAvailabilityTest(TestCase):
    """Product detail availability and effective price.

    Buyability comes from the *same* cart business rule
    (``apps.cart.services.cart.build_line``), so these tests pin the
    product page against that shared source of truth — no duplicated
    supplier/price logic is tested here.
    """

    def setUp(self):
        self.supplier = make_supplier()
        self.product = make_product(
            title="محصول تست", selling_price=Decimal("100000")
        )
        self.url = reverse("catalog:product_detail", args=[self.product.slug])

    def supply(self, **kwargs):
        return make_supply(self.product, self.supplier, **kwargs)

    # --- Availability ------------------------------------------------------

    def test_available_product_shows_buyable_state(self):
        self.supply()
        response = self.client.get(self.url)

        self.assertContains(response, "موجود")
        self.assertContains(response, "<button type=\"submit\"")
        self.assertNotContains(response, "این محصول در حال حاضر تأمین‌کننده فعالی ندارد")
        # The cart form is a real POST even when the button is enabled.
        self.assertContains(response, 'action="{}"'.format(reverse("cart:add")))

    def test_product_without_effective_supplier_disables_add_to_cart(self):
        response = self.client.get(self.url)

        self.assertContains(response, "این محصول در حال حاضر تأمین‌کننده فعالی ندارد")
        self.assertContains(response, "disabled")
        # The form stays a real POST — the disabled button is UX only.
        self.assertContains(response, 'action="{}"'.format(reverse("cart:add")))

    def test_out_of_stock_supplier_product_disables_add_to_cart(self):
        self.supply(availability=SupplierProduct.Availability.OUT_OF_STOCK)
        response = self.client.get(self.url)

        self.assertContains(response, "این محصول در حال حاضر تأمین‌کننده فعالی ندارد")
        self.assertContains(response, "disabled")

    def test_inactive_supplier_disables_add_to_cart(self):
        Supplier.objects.filter(pk=self.supplier.pk).update(is_active=False)
        response = self.client.get(self.url)

        self.assertContains(response, "این محصول در حال حاضر تأمین‌کننده فعالی ندارد")
        self.assertContains(response, "disabled")

    def test_inactive_supply_row_disables_add_to_cart(self):
        self.supply(is_active=False)
        response = self.client.get(self.url)

        self.assertContains(response, "این محصول در حال حاضر تأمین‌کننده فعالی ندارد")
        self.assertContains(response, "disabled")

    def test_product_without_price_shows_placeholder_and_disabled_button(self):
        Product.objects.filter(pk=self.product.pk).update(
            selling_price=None, discount_price=None
        )
        self.supply()
        response = self.client.get(self.url)

        self.assertContains(response, "قیمت هنوز تعیین نشده")
        self.assertContains(response, "قیمت این محصول هنوز تعیین نشده است")
        self.assertNotContains(response, 'class="price')
        self.assertContains(response, "disabled")

    # --- Effective price ---------------------------------------------------

    def test_product_detail_uses_effective_price(self):
        self.supply()  # no min/max → no clamping
        html = self.client.get(self.url).content.decode()

        self.assertIn('class="price h5"', html)
        self.assertIn(money(Decimal("100000")), html)

    def test_product_detail_clamps_price_to_supplier_minimum(self):
        self.supply(min_selling_price=Decimal("150000"))
        html = self.client.get(self.url).content.decode()

        self.assertIn(money(Decimal("150000")), html)
        self.assertNotIn(money(Decimal("100000")), html)

    def test_product_detail_clamps_price_to_supplier_maximum(self):
        self.supply(max_selling_price=Decimal("80000"))
        html = self.client.get(self.url).content.decode()

        self.assertIn(money(Decimal("80000")), html)
        self.assertNotIn(money(Decimal("100000")), html)

    # --- Discount display guard --------------------------------------------

    def test_discount_badge_shown_for_ordinary_discount(self):
        Product.objects.filter(pk=self.product.pk).update(
            discount_price=Decimal("80000")
        )
        self.supply()  # no min/max → the discounted price survives untouched
        html = self.client.get(self.url).content.decode()

        self.assertIn(money(Decimal("80000")), html)
        self.assertIn(money(Decimal("100000")), html)  # old price
        self.assertIn("تخفیف", html)

    def test_discount_badge_hidden_when_price_is_clamped(self):
        Product.objects.filter(pk=self.product.pk).update(
            discount_price=Decimal("80000")
        )
        self.supply(min_selling_price=Decimal("120000"))  # clamps 80000 → 120000
        html = self.client.get(self.url).content.decode()

        self.assertIn(money(Decimal("120000")), html)
        # A clamped price is not a discount — no old price, no badge.
        self.assertNotIn("تخفیف", html)
        self.assertNotIn("price-old", html)

    # --- Query budget ------------------------------------------------------

    def test_product_detail_query_budget(self):
        self.supply()  # the effective-supplier query must actually run
        with self.assertNumQueries(4):
            self.client.get(self.url)

    # --- Gallery accessibility ----------------------------------------------

    def test_gallery_container_has_group_semantics(self):
        self.product.images.create(image=build_image_file())
        html = self.client.get(self.url).content.decode()

        self.assertIn('role="group"', html)
        self.assertIn('aria-label="تصاویر محصول"', html)



class CategoryViewTest(TestCase):
    """Category list/detail: active filtering, direct products and 404s."""

    def setUp(self):
        self.parent = Category.objects.create(name="موبایل")
        self.child = Category.objects.create(name="سامسونگ", parent=self.parent)
        self.other = Category.objects.create(name="لوازم خانگی")
        self.child_product = Product.objects.create(
            title="گوشی گلکسی", category=self.child
        )
        self.other_product = Product.objects.create(title="یخچال", category=self.other)

    def test_list_returns_200_and_shows_root_categories(self):
        response = self.client.get(reverse("catalog:category_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "موبایل")
        self.assertContains(response, "سامسونگ")

    def test_inactive_root_category_is_hidden(self):
        Category.objects.filter(pk=self.other.pk).update(is_active=False)
        response = self.client.get(reverse("catalog:category_list"))
        self.assertNotContains(response, "لوازم خانگی")

    def test_inactive_child_category_is_hidden(self):
        Category.objects.filter(pk=self.child.pk).update(is_active=False)
        response = self.client.get(reverse("catalog:category_list"))
        self.assertNotContains(response, "سامسونگ")

    def test_detail_returns_200(self):
        response = self.client.get(
            reverse("catalog:category_detail", args=[self.parent.slug])
        )
        self.assertEqual(response.status_code, 200)

    def test_detail_shows_child_category_links_only_when_active(self):
        url = reverse("catalog:category_detail", args=[self.parent.slug])
        self.assertContains(self.client.get(url), "سامسونگ")

        Category.objects.filter(pk=self.child.pk).update(is_active=False)
        self.assertNotContains(self.client.get(url), "سامسونگ")

    def test_detail_lists_only_direct_products(self):
        response = self.client.get(
            reverse("catalog:category_detail", args=[self.parent.slug])
        )
        # The child category product is NOT merged into the parent listing.
        self.assertNotContains(response, "گوشی گلکسی")
        # ...but the child category itself is offered as a link.
        self.assertContains(response, "سامسونگ")

    def test_detail_lists_own_products(self):
        response = self.client.get(
            reverse("catalog:category_detail", args=[self.child.slug])
        )
        self.assertContains(response, "گوشی گلکسی")
        self.assertNotContains(response, "یخچال")

    def test_detail_hides_inactive_products(self):
        Product.objects.filter(pk=self.child_product.pk).update(is_active=False)
        response = self.client.get(
            reverse("catalog:category_detail", args=[self.child.slug])
        )
        self.assertNotContains(response, "گوشی گلکسی")

    def test_inactive_category_detail_returns_404(self):
        Category.objects.filter(pk=self.child.pk).update(is_active=False)
        response = self.client.get(
            reverse("catalog:category_detail", args=[self.child.slug])
        )
        self.assertEqual(response.status_code, 404)

    def test_unknown_category_returns_404(self):
        response = self.client.get(
            reverse("catalog:category_detail", args=["ناموجود"])
        )
        self.assertEqual(response.status_code, 404)

    def test_detail_paginates_products(self):
        for index in range(13):
            Product.objects.create(title=f"کالای {index}", category=self.parent)
        response = self.client.get(
            reverse("catalog:category_detail", args=[self.parent.slug])
        )
        self.assertEqual(len(response.context["page_obj"]), 12)


class FormattingFilterTest(SimpleTestCase):
    """Presentation filters: Persian digits, separators and no currency unit."""

    def test_persian_digits_converts_ascii_digits(self):
        self.assertEqual(persian_digits(1234), "۱۲۳۴")

    def test_persian_digits_converts_digits_inside_text(self):
        self.assertEqual(persian_digits("صفحه 12"), "صفحه ۱۲")

    def test_persian_digits_returns_empty_string_for_none(self):
        self.assertEqual(persian_digits(None), "")

    def test_money_uses_thousands_separator_and_persian_digits(self):
        self.assertEqual(money(Decimal("1250000")), "۱,۲۵۰,۰۰۰")

    def test_money_returns_empty_string_for_missing_price(self):
        self.assertEqual(money(None), "")
        self.assertEqual(money(""), "")

    def test_money_never_appends_a_currency_unit(self):
        formatted = money(Decimal("1000"))
        for unit in ("تومان", "ریال", "IRT", "IRR"):
            self.assertNotIn(unit, formatted)


class CatalogNavigationTest(TestCase):
    """The catalog is reachable from the shared layout."""

    def test_home_page_links_to_catalog(self):
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, reverse("catalog:product_list"))
        self.assertContains(response, reverse("catalog:category_list"))
