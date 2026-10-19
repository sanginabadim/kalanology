"""Phase 2 tests — catalog models, validation layers, views and formatting."""

import re
import shutil
import tempfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from PIL import Image

from apps.accounts.models import User
from apps.cart.services.cart import build_line
from apps.core.templatetags.formatting import money, persian_digits
from apps.suppliers.models import Supplier, SupplierProduct
from apps.suppliers.services.selection import get_effective_supplier_product
from apps.suppliers.tests import make_product, make_supply, make_supplier

from .models import Category, Product, ProductImage, ProductReview
from .utils import MAX_IMAGE_SIZE_BYTES, validate_image_size
from .watermark import (
    WATERMARK_MARGIN_RATIO,
    WATERMARK_MARKER,
    WATERMARK_WIDTH_RATIO,
    logo_path,
)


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
        self.assertTrue(
            image.image.name.startswith("products/gallery/"), image.image.name
        )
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


class ProductImageWatermarkTest(TempMediaMixin, TestCase):
    """Phase 15-A — unified watermarking of main and gallery images.

    Every test uses synthetic in-memory images and a temporary MEDIA_ROOT;
    no real product file, network service or production database is touched.
    """

    HOST_COLOR = (10, 20, 30)

    def setUp(self):
        # TempMediaMixin shares one folder per class; start every test clean
        # so file-count assertions stay meaningful.
        shutil.rmtree(self._temp_media, ignore_errors=True)
        Path(self._temp_media).mkdir(parents=True, exist_ok=True)
        self.product = Product.objects.create(title="گوشی")

    # -- helpers ----------------------------------------------------------
    def build_image(
        self,
        name="photo.jpg",
        size=(200, 150),
        image_format="JPEG",
        mode="RGB",
        color=HOST_COLOR,
    ):
        buffer = BytesIO()
        Image.new(mode, size, color).save(buffer, format=image_format)
        content_types = {
            "JPEG": "image/jpeg",
            "PNG": "image/png",
            "WEBP": "image/webp",
        }
        return SimpleUploadedFile(
            name, buffer.getvalue(), content_type=content_types[image_format]
        )

    def storage_of(self, field_file):
        return field_file.storage

    def stored_files(self):
        """Relative paths of every file written under the temp MEDIA_ROOT."""
        root = Path(self._temp_media)
        return sorted(
            str(path.relative_to(root)).replace("\\", "/")
            for path in root.rglob("*")
            if path.is_file()
        )

    def open_stored(self, field_file):
        """Open the stored file of an image field as a loaded PIL image."""
        handle = field_file.storage.open(field_file.name, "rb")
        try:
            image = Image.open(handle)
            image.load()
            return image
        finally:
            handle.close()

    def watermark_rect(self, size):
        """Expected watermark rectangle for a host image of ``size``."""
        with Image.open(logo_path()) as logo:
            logo_width, logo_height = logo.size
        width, height = size
        target_w = max(1, round(width * WATERMARK_WIDTH_RATIO))
        target_h = max(1, round(logo_height * (target_w / logo_width)))
        if target_h > height:
            scale = height / logo_height
            target_w = max(1, round(logo_width * scale))
            target_h = max(1, round(logo_height * scale))
        margin = round(width * WATERMARK_MARGIN_RATIO)
        x = max(0, width - target_w - margin)
        y = max(0, height - target_h - margin)
        return x, y, target_w, target_h

    # -- 1–2: both image paths produce watermarked output ------------------
    def test_main_image_upload_produces_watermarked_output(self):
        self.product.main_image = self.build_image("photo.jpg")
        self.product.save()
        self.product.refresh_from_db()

        name = self.product.main_image.name
        self.assertIn(WATERMARK_MARKER, Path(name).stem)
        image = self.open_stored(self.product.main_image)
        self.assertEqual(image.format, "JPEG")
        # the logo really landed in the bottom-right corner
        x, y, w, h = self.watermark_rect(image.size)
        pixel = image.getpixel((x + w // 2, y + h // 2))
        self.assertNotEqual(pixel[:3], self.HOST_COLOR)

    def test_gallery_image_upload_is_watermarked(self):
        gallery = ProductImage.objects.create(
            product=self.product, image=self.build_image("gallery.jpg")
        )
        self.assertIn(WATERMARK_MARKER, Path(gallery.image.name).stem)
        image = self.open_stored(gallery.image)
        self.assertEqual(image.format, "JPEG")
        x, y, w, h = self.watermark_rect(image.size)
        pixel = image.getpixel((x + w // 2, y + h // 2))
        self.assertNotEqual(pixel[:3], self.HOST_COLOR)

    # -- 3: original preserved, output is a separate file ------------------
    def test_original_upload_is_preserved_and_output_is_separate(self):
        # Simulate the admin path: the upload is already committed to storage.
        self.product.main_image.save(
            "original.jpg", self.build_image("original.jpg"), save=False
        )
        original_name = self.product.main_image.name

        self.product.save()
        output_name = self.product.main_image.name

        self.assertNotEqual(output_name, original_name)
        self.assertIn(WATERMARK_MARKER, Path(output_name).stem)
        self.assertTrue(self.storage_of(self.product.main_image).exists(original_name))
        self.assertTrue(self.storage_of(self.product.main_image).exists(output_name))

    # -- 4: no reprocessing on a plain re-save -----------------------------
    def test_plain_resave_does_not_reprocess(self):
        self.product.main_image = self.build_image()
        self.product.save()
        self.product.refresh_from_db()
        files_before = self.stored_files()
        name_before = self.product.main_image.name

        self.product.title = "عنوان جدید"
        self.product.save()
        self.product.refresh_from_db()

        self.assertEqual(self.stored_files(), files_before)
        self.assertEqual(self.product.main_image.name, name_before)

    # -- 5: replacing the image produces a new watermarked output ----------
    def test_replacing_the_image_creates_a_new_watermarked_output(self):
        self.product.main_image = self.build_image("first.jpg")
        self.product.save()
        self.product.refresh_from_db()
        first_name = self.product.main_image.name

        self.product.main_image.save(
            "second.jpg", self.build_image("second.jpg"), save=False
        )
        self.product.save()
        self.product.refresh_from_db()
        second_name = self.product.main_image.name

        self.assertNotEqual(second_name, first_name)
        self.assertIn(WATERMARK_MARKER, Path(second_name).stem)
        self.assertIn(WATERMARK_MARKER, Path(first_name).stem)
        # the previous output is left untouched on disk
        self.assertTrue(self.storage_of(self.product.main_image).exists(first_name))

    # -- 5b: a file already marked as watermarked is never reprocessed -----
    def test_already_marked_file_is_not_processed_again(self):
        self.product.main_image = self.build_image()
        self.product.save()
        self.product.refresh_from_db()

        # Simulate someone pointing the field at an existing watermarked file.
        with self.product.main_image.open("rb") as handle:
            copied = self.product.main_image.storage.save(
                "products/main/copied_wm.jpg", ContentFile(handle.read())
            )
        files_before = self.stored_files()
        self.product.main_image.name = copied
        self.product.save()
        self.product.refresh_from_db()

        self.assertEqual(self.product.main_image.name, copied)
        self.assertEqual(self.stored_files(), files_before)

    # -- 6: dimensions are preserved ---------------------------------------
    def test_dimensions_are_preserved(self):
        for size in ((200, 150), (64, 128), (31, 31)):
            with self.subTest(size=size):
                product = Product.objects.create(title=f"محصول-{size[0]}")
                product.main_image = self.build_image(size=size)
                product.save()
                product.refresh_from_db()
                image = self.open_stored(product.main_image)
                self.assertEqual(image.size, size)

    # -- 7: formats and transparency ---------------------------------------
    def test_png_transparency_is_preserved(self):
        self.product.main_image = self.build_image(
            "photo.png", size=(120, 90), image_format="PNG",
            mode="RGBA", color=(255, 0, 0, 128),
        )
        self.product.save()
        self.product.refresh_from_db()

        self.assertTrue(self.product.main_image.name.endswith(".png"))
        image = self.open_stored(self.product.main_image)
        self.assertEqual(image.format, "PNG")
        self.assertEqual(image.mode, "RGBA")
        # a pixel far from the watermark keeps the original alpha
        self.assertEqual(image.getpixel((2, 2)), (255, 0, 0, 128))

    def test_jpeg_output_stays_rgb(self):
        self.product.main_image = self.build_image("photo.jpeg")
        self.product.save()
        self.product.refresh_from_db()
        image = self.open_stored(self.product.main_image)
        self.assertEqual(image.format, "JPEG")
        self.assertEqual(image.mode, "RGB")

    def test_webp_output_is_watermarked_when_supported(self):
        if "WEBP" not in Image.SAVE:
            self.skipTest("this Pillow build has no WebP support")
        self.product.main_image = self.build_image(
            "photo.webp", image_format="WEBP"
        )
        self.product.save()
        self.product.refresh_from_db()
        self.assertTrue(self.product.main_image.name.endswith(".webp"))
        image = self.open_stored(self.product.main_image)
        self.assertEqual(image.format, "WEBP")
        x, y, w, h = self.watermark_rect(image.size)
        pixel = image.getpixel((x + w // 2, y + h // 2))
        self.assertNotEqual(pixel[:3], self.HOST_COLOR)

    # -- 8: a corrupt file never becomes the published image ---------------
    def test_corrupt_file_is_rejected_and_not_registered(self):
        self.product.main_image = SimpleUploadedFile(
            "bad.jpg", b"not an image", content_type="image/jpeg"
        )
        with self.assertRaises(ValidationError):
            self.product.save()

        self.product.refresh_from_db()
        self.assertFalse(self.product.main_image.name)
        self.assertEqual(self.stored_files(), [])

    def test_unsupported_extension_is_rejected_on_save(self):
        buffer = BytesIO()
        Image.new("RGB", (10, 10), self.HOST_COLOR).save(buffer, format="GIF")
        self.product.main_image = SimpleUploadedFile(
            "anim.gif", buffer.getvalue(), content_type="image/gif"
        )
        with self.assertRaises(ValidationError):
            self.product.save()

        self.product.refresh_from_db()
        self.assertFalse(self.product.main_image.name)
        self.assertEqual(self.stored_files(), [])

    # -- 9: processing failure leaves no invalid reference -----------------
    def test_processing_failure_leaves_no_model_reference(self):
        with mock.patch(
            "apps.catalog.watermark.watermark_image",
            side_effect=OSError("disk exploded"),
        ):
            self.product.main_image = self.build_image()
            with self.assertRaises(ValidationError):
                self.product.save()

        self.product.refresh_from_db()
        self.assertFalse(self.product.main_image.name)
        self.assertEqual(self.stored_files(), [])

    # -- 10: failed row write removes the fresh watermark output -----------
    def test_failed_row_write_removes_watermark_output(self):
        self.product.main_image.save(
            "keepme.jpg", self.build_image("keepme.jpg"), save=False
        )
        original_name = self.product.main_image.name
        files_before = self.stored_files()

        with mock.patch(
            "django.db.models.Model.save", side_effect=OSError("write failed")
        ):
            with self.assertRaises(OSError):
                self.product.save()

        # The watermark output was cleaned up; the (admin-style) original
        # upload remains — documented as an acceptable admin-path orphan.
        self.assertEqual(self.stored_files(), files_before)
        self.product.refresh_from_db()
        self.assertFalse(self.product.main_image.name)

    # -- 11: existing validation layers are untouched ----------------------
    def test_size_and_extension_validation_still_apply(self):
        oversized = Product(
            title="بزرگ", slug="بزرگ-۱",
            main_image=SimpleUploadedFile("big.jpg", b"x" * (MAX_IMAGE_SIZE_BYTES + 1)),
        )
        with self.assertRaises(ValidationError):
            oversized.full_clean()

        wrong_ext = Product(
            title="نامعتبر", slug="نامعتبر-۱",
            main_image=SimpleUploadedFile("evil.exe", b"not an image"),
        )
        with self.assertRaises(ValidationError):
            wrong_ext.full_clean()

        valid = Product(
            title="معتبر", slug="معتبر-۱", main_image=self.build_image()
        )
        valid.full_clean()  # must not raise

    # -- 12: slug behaviour survives the watermark hook --------------------
    def test_slug_generation_still_works(self):
        product = Product.objects.create(
            title="دوربین", main_image=self.build_image()
        )
        product.refresh_from_db()
        self.assertEqual(product.slug, "دوربین")
        self.assertIn(WATERMARK_MARKER, Path(product.main_image.name).stem)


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

    def test_rendered_price_carries_the_persian_currency_unit(self):
        # Phase 9-C decision: prices render with «تومان» (never «ریال»).
        # The detail page renders the *buyable* price, which needs an effective
        # supplier; give this product one at the approved setup level.
        make_supply(self.product, make_supplier(), supplier_cost=Decimal("80"))
        response = self.client.get(self.url())
        self.assertContains(response, "۱۰۰")
        self.assertContains(response, "تومان")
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


class ProductDetailAvailabilityTest(TempMediaMixin, TestCase):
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
        # Phase 10 added the review section: the review list (authors joined)
        # is exactly one extra query — never one per review row.
        with self.assertNumQueries(5):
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

    def test_money_uses_thousands_separator_persian_digits_and_toman(self):
        self.assertEqual(money(Decimal("1250000")), "۱,۲۵۰,۰۰۰ تومان")

    def test_money_returns_empty_string_for_missing_price(self):
        self.assertEqual(money(None), "")
        self.assertEqual(money(""), "")

    def test_money_appends_only_the_persian_toman_unit(self):
        formatted = money(Decimal("1000"))
        self.assertIn("تومان", formatted)
        for unit in ("ریال", "IRT", "IRR"):
            self.assertNotIn(unit, formatted)


class CatalogNavigationTest(TestCase):
    """The catalog is reachable from the shared layout."""

    def test_home_page_links_to_catalog(self):
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, reverse("catalog:product_list"))
        self.assertContains(response, reverse("catalog:category_list"))


class ProductCardConsistencyTest(TestCase):
    """Phase 8 — listing cards speak the cart's own language.

    The card never judges availability or price itself: every scenario is
    asserted both on the rendered page and against ``build_line`` (the cart's
    verdict, with the same effective supplier), so catalog and cart can never
    drift apart.
    """

    PRICE = Decimal("100000")

    def setUp(self):
        self.supplier = make_supplier()

    # -- helpers ------------------------------------------------------------
    def priced_product(self, **kwargs):
        kwargs.setdefault("selling_price", self.PRICE)
        return make_product(**kwargs)

    def card_for(self, product):
        response = self.client.get(reverse("catalog:product_list"))
        return next(c for c in response.context["cards"] if c.product == product)

    def assert_matches_cart(self, product, card):
        """Source-of-truth check: the card must equal the cart's own line."""
        expected = build_line(
            product, 1, supplier_product=get_effective_supplier_product(product)
        )
        self.assertEqual(card.line.is_available, expected.is_available)
        self.assertEqual(card.line.unit_price, expected.unit_price)
        self.assertEqual(card.line.reason, expected.reason)
        self.assertEqual(card.line.supplier_product, expected.supplier_product)

    # -- scenarios ----------------------------------------------------------
    def test_available_product_shows_price_and_matches_cart(self):
        product = self.priced_product()
        make_supply(product, self.supplier)
        card = self.card_for(product)

        self.assertTrue(card.line.is_available)
        self.assertEqual(card.line.unit_price, product.final_price)
        html = self.client.get(reverse("catalog:product_list")).content.decode()
        self.assertIn(money(self.PRICE), html)
        self.assertNotIn("ناموجود", html)
        self.assert_matches_cart(product, card)

    def test_out_of_stock_supply_is_unavailable_and_unpriced(self):
        product = self.priced_product()
        make_supply(
            product,
            self.supplier,
            availability=SupplierProduct.Availability.OUT_OF_STOCK,
        )
        card = self.card_for(product)

        self.assertFalse(card.line.is_available)
        self.assertIsNone(card.line.unit_price)
        self.assertContains(self.client.get(reverse("catalog:product_list")), "ناموجود")
        self.assert_matches_cart(product, card)

    def test_product_without_supplier_is_unavailable_and_unpriced(self):
        product = self.priced_product()
        card = self.card_for(product)

        self.assertFalse(card.line.is_available)
        self.assertIsNone(card.line.unit_price)
        self.assert_matches_cart(product, card)

    def test_supplier_without_effective_price_is_unavailable(self):
        product = make_product(title="بدون قیمت", selling_price=None)
        make_supply(product, self.supplier)
        card = self.card_for(product)

        self.assertFalse(card.line.is_available)
        self.assertIsNone(card.line.unit_price)
        self.assert_matches_cart(product, card)

    def test_min_clamped_card_price_equals_effective_price(self):
        product = self.priced_product(selling_price=Decimal("50000"))
        make_supply(product, self.supplier, min_selling_price=Decimal("80000"))
        card = self.card_for(product)

        self.assertTrue(card.line.is_available)
        self.assertEqual(card.line.unit_price, Decimal("80000"))
        self.assert_matches_cart(product, card)

    def test_max_clamped_card_price_equals_effective_price(self):
        product = self.priced_product(selling_price=Decimal("200000"))
        make_supply(product, self.supplier, max_selling_price=Decimal("150000"))
        card = self.card_for(product)

        self.assertTrue(card.line.is_available)
        self.assertEqual(card.line.unit_price, Decimal("150000"))
        self.assert_matches_cart(product, card)

    def test_discount_without_clamp_keeps_old_price_and_badge(self):
        product = self.priced_product(discount_price=Decimal("80000"))
        make_supply(product, self.supplier)
        card = self.card_for(product)

        self.assertTrue(card.line.is_available)
        self.assertEqual(card.line.unit_price, Decimal("80000"))
        html = self.client.get(reverse("catalog:product_list")).content.decode()
        self.assertIn(money(Decimal("80000")), html)
        self.assertIn("price-old", html)
        self.assertIn("تخفیف", html)
        self.assert_matches_cart(product, card)

    def test_clamped_discount_hides_old_price_and_badge(self):
        product = self.priced_product(discount_price=Decimal("80000"))
        make_supply(product, self.supplier, min_selling_price=Decimal("120000"))
        card = self.card_for(product)

        self.assertTrue(card.line.is_available)
        self.assertEqual(card.line.unit_price, Decimal("120000"))
        # A clamped price is not a discount — no old price, no badge.
        self.assertNotIn("price-old", self.client.get(
            reverse("catalog:product_list")
        ).content.decode())
        self.assertNotIn("تخفیف", self.client.get(
            reverse("catalog:product_list")
        ).content.decode())
        self.assert_matches_cart(product, card)

    def test_inactive_product_is_not_listed(self):
        product = self.priced_product(is_active=False)
        make_supply(product, self.supplier)
        response = self.client.get(reverse("catalog:product_list"))

        self.assertNotContains(response, product.title)
        self.assertEqual(
            [c.product for c in response.context["cards"] if c.product == product], []
        )

    def test_supplier_price_range_only_clamps_never_widens(self):
        """Inside the announced window the product's own price is kept as-is."""
        product = self.priced_product()
        make_supply(
            product,
            self.supplier,
            min_selling_price=Decimal("90000"),
            max_selling_price=Decimal("110000"),
        )
        card = self.card_for(product)

        self.assertTrue(card.line.is_available)
        self.assertEqual(card.line.unit_price, self.PRICE)
        self.assert_matches_cart(product, card)

    # -- query regression ---------------------------------------------------
    def test_listing_queries_do_not_grow_with_products(self):
        for index in range(3):
            product = self.priced_product(title=f"کالا {index}")
            make_supply(product, self.supplier)
        url = reverse("catalog:product_list")
        with CaptureQueriesContext(connection) as base_ctx:
            self.client.get(url)

        for index in range(3, 9):
            product = self.priced_product(title=f"کالا {index}")
            make_supply(product, self.supplier)
        with CaptureQueriesContext(connection) as grown_ctx:
            self.client.get(url)

        # Prefetches keep the cost flat: images and supplier candidates are
        # one query per page, never one per product.
        self.assertEqual(len(grown_ctx), len(base_ctx))


class NavbarMyOrdersTest(TestCase):
    """Phase 8 — the shared navbar links authenticated users to their orders."""

    def test_authenticated_user_sees_my_orders_link(self):
        user = User.objects.create_user(phone="09120000001")
        self.client.force_login(user)
        response = self.client.get(reverse("catalog:product_list"))

        self.assertContains(response, reverse("orders:order_list"))
        self.assertContains(response, "سفارش‌های من")

    def test_anonymous_user_does_not_see_my_orders_link(self):
        response = self.client.get(reverse("catalog:product_list"))

        self.assertNotContains(response, reverse("orders:order_list"))
        self.assertNotContains(response, "سفارش‌های من")

    def test_my_orders_link_costs_no_extra_queries(self):
        """The link is static markup: rendering it never touches the orders table.

        Authentication itself adds a fixed overhead (session, user, cart link),
        which is asserted below as a constant — the *link* must not query
        orders per request.
        """
        url = reverse("catalog:product_list")
        with CaptureQueriesContext(connection) as anonymous_ctx:
            self.client.get(url)

        user = User.objects.create_user(phone="09120000001")
        self.client.force_login(user)
        with CaptureQueriesContext(connection) as authenticated_ctx:
            self.client.get(url)

        # Fixed auth overhead (session + user + cart count) — nothing orders-related.
        self.assertFalse(
            any("orders_order" in q["sql"] for q in authenticated_ctx),
            authenticated_ctx.captured_queries,
        )
        # And the overhead is constant, never per-row.
        self.assertEqual(
            len(authenticated_ctx),
            len(anonymous_ctx) + 3,
            authenticated_ctx.captured_queries,
        )



# =========================================================================
# Phase 10 — Product user reviews
# =========================================================================

REVIEW_TEXT = "محصول خیلی خوبی بود و راضی بودم."


def make_order_with_product(user, product, status):
    """Create an order (bypassing checkout) whose single item points at product."""
    from apps.orders.models import Order, OrderItem

    order = Order.objects.create(
        user=user,
        number=f"TMP-{user.pk}-{product.pk}-{status}",
        full_name="علی رضایی",
        phone="09123456789",
        province="تهران",
        city="تهران",
        address="خیابان آزادی، پلاک ۵",
        items_total=Decimal("1000000"),
        total_price=Decimal("1000000"),
        status=status,
    )
    OrderItem.objects.create(
        order=order,
        product=product,
        product_title=product.title,
        unit_price=Decimal("1000000"),
        quantity=1,
        line_total=Decimal("1000000"),
    )
    return order


class ProductReviewModelTest(TestCase):
    """Model layer: defaults, author masking and the database constraints."""

    def setUp(self):
        self.user = User.objects.create_user(phone="09123456789")
        self.product = make_product(title="محصول نظر")
        self.review = ProductReview.objects.create(
            user=self.user, product=self.product, body=REVIEW_TEXT
        )

    def test_defaults_and_str(self):
        self.assertFalse(self.review.is_verified_purchase)
        self.assertIn(REVIEW_TEXT[:40], str(self.review))

    def test_author_display_masks_the_phone_number(self):
        self.assertEqual(self.review.author_display, "0912***789")

    def test_author_display_never_leaks_the_full_phone(self):
        self.assertNotIn("09123456789", self.review.author_display)

    def test_unique_constraint_rejects_a_second_review_same_product(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ProductReview.objects.create(
                    user=self.user, product=self.product, body="نظر دوم متفاوت"
                )

    def test_user_can_review_a_different_product(self):
        other = make_product(title="محصول دیگر")
        ProductReview.objects.create(user=self.user, product=other, body=REVIEW_TEXT)
        self.assertEqual(self.user.product_reviews.count(), 2)

    def test_body_below_minimum_is_rejected_by_the_database(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ProductReview.objects.create(
                    user=self.user, product=make_product(title="کوتاه"), body="abcd"
                )

    def test_body_above_maximum_is_rejected_by_the_database(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ProductReview.objects.create(
                    user=self.user, product=make_product(title="بلند"), body="ا" * 2001
                )

    def test_boundary_lengths_are_accepted(self):
        ProductReview.objects.create(
            user=self.user, product=make_product(title="حداقل"), body="ا" * 5
        )
        ProductReview.objects.create(
            user=self.user, product=make_product(title="حداکثر"), body="ب" * 2000
        )
        self.assertEqual(self.user.product_reviews.count(), 3)

    def test_deleting_the_product_cascades_the_reviews(self):
        self.product.delete()
        self.assertEqual(ProductReview.objects.count(), 0)

    def test_user_deletion_is_protected(self):
        from django.db.models import ProtectedError

        with self.assertRaises(ProtectedError):
            self.user.delete()


class ReviewFormTest(TestCase):
    """Form layer: trimming, boundaries and Persian error messages.

    A plain ``TestCase`` (not ``SimpleTestCase``): Django's ``ModelForm``
    validation runs ``validate_constraints()``, which issues a database query —
    the expression-based body-length constraint is checked in SQL.
    """

    def _form(self, body):
        from .forms import ReviewForm

        return ReviewForm(data={"body": body})

    def test_whitespace_only_is_invalid(self):
        self.assertFalse(self._form("     ").is_valid())

    def test_empty_is_invalid(self):
        self.assertFalse(self._form("").is_valid())

    def test_below_minimum_is_invalid(self):
        self.assertFalse(self._form("abcd").is_valid())

    def test_exact_minimum_is_valid(self):
        form = self._form("abcde")
        self.assertTrue(form.is_valid(), form.errors)

    def test_exact_maximum_is_valid(self):
        form = self._form("ا" * 2000)
        self.assertTrue(form.is_valid(), form.errors)

    def test_above_maximum_is_invalid(self):
        self.assertFalse(self._form("ا" * 2001).is_valid())

    def test_value_is_trimmed(self):
        form = self._form("   متن معتبر است   ")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["body"], "متن معتبر است")

    def test_errors_are_persian(self):
        errors = self._form("ab").errors
        self.assertIn("حداقل", errors["body"][0])

    def test_only_body_is_a_form_field(self):
        from .forms import ReviewForm

        self.assertEqual(list(ReviewForm.base_fields), ["body"])


class ReviewViewTest(TestCase):
    """HTTP layer: auth, POST-only, ownership, XSS and the product page UI."""

    def setUp(self):
        self.product = make_product(title="محصول صفحه", slug="reviewed")
        self.author = User.objects.create_user(phone="09123456789")
        self.stranger = User.objects.create_user(phone="09120000002")
        self.detail_url = reverse("catalog:product_detail", kwargs={"slug": "reviewed"})
        self.create_url = reverse(
            "catalog:product_review_create", kwargs={"slug": "reviewed"}
        )

    def _review_for(self, user, product=None, **kwargs):
        body = kwargs.pop("body", REVIEW_TEXT)
        return ProductReview.objects.create(
            user=user, product=product or self.product, body=body, **kwargs
        )

    # --- authentication -----------------------------------------------------

    def test_anonymous_create_is_redirected_to_login(self):
        response = self.client.post(self.create_url, {"body": REVIEW_TEXT})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/", response.url)

    def test_anonymous_cannot_create_a_review(self):
        self.client.post(self.create_url, {"body": REVIEW_TEXT})
        self.assertEqual(ProductReview.objects.count(), 0)

    def test_authenticated_create_succeeds_with_a_message(self):
        self.client.force_login(self.author)
        response = self.client.post(self.create_url, {"body": REVIEW_TEXT}, follow=True)
        self.assertEqual(ProductReview.objects.count(), 1)
        messages = [str(m) for m in response.context["messages"]]
        self.assertTrue(any("ثبت شد" in m for m in messages))

    # --- POST-only ------------------------------------------------------------

    def test_get_on_create_is_not_allowed(self):
        self.client.force_login(self.author)
        response = self.client.get(self.create_url)
        self.assertEqual(response.status_code, 405)
        self.assertEqual(ProductReview.objects.count(), 0)

    def test_get_on_delete_is_not_allowed(self):
        review = self._review_for(self.author)
        self.client.force_login(self.author)
        response = self.client.get(
            reverse("catalog:review_delete", kwargs={"review_id": review.pk})
        )
        self.assertEqual(response.status_code, 405)
        self.assertTrue(ProductReview.objects.filter(pk=review.pk).exists())

    # --- CSRF -----------------------------------------------------------------

    def test_post_without_csrf_is_rejected(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.author)
        response = strict.post(self.create_url, {"body": REVIEW_TEXT})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(ProductReview.objects.count(), 0)

    # --- duplicate / validation -------------------------------------------------

    def test_duplicate_create_is_handled_cleanly(self):
        self._review_for(self.author)
        self.client.force_login(self.author)
        response = self.client.post(self.create_url, {"body": REVIEW_TEXT}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ProductReview.objects.count(), 1)

    def test_whitespace_only_post_is_rejected_with_a_persian_message(self):
        self.client.force_login(self.author)
        response = self.client.post(self.create_url, {"body": "   "}, follow=True)
        self.assertEqual(ProductReview.objects.count(), 0)
        messages = [str(m) for m in response.context["messages"]]
        self.assertTrue(any("خالی" in m for m in messages), messages)

    # --- verified purchase ----------------------------------------------------

    def test_paid_purchase_is_verified(self):
        make_order_with_product(self.author, self.product, "paid")
        self.client.force_login(self.author)
        self.client.post(self.create_url, {"body": REVIEW_TEXT})
        self.assertTrue(ProductReview.objects.first().is_verified_purchase)

    def test_processing_purchase_is_verified(self):
        make_order_with_product(self.author, self.product, "processing")
        self.client.force_login(self.author)
        self.client.post(self.create_url, {"body": REVIEW_TEXT})
        self.assertTrue(ProductReview.objects.first().is_verified_purchase)

    def test_shipped_purchase_is_verified(self):
        make_order_with_product(self.author, self.product, "shipped")
        self.client.force_login(self.author)
        self.client.post(self.create_url, {"body": REVIEW_TEXT})
        self.assertTrue(ProductReview.objects.first().is_verified_purchase)

    def test_delivered_purchase_is_verified(self):
        make_order_with_product(self.author, self.product, "delivered")
        self.client.force_login(self.author)
        self.client.post(self.create_url, {"body": REVIEW_TEXT})
        self.assertTrue(ProductReview.objects.first().is_verified_purchase)

    def test_pending_payment_is_not_verified(self):
        make_order_with_product(self.author, self.product, "pending_payment")
        self.client.force_login(self.author)
        self.client.post(self.create_url, {"body": REVIEW_TEXT})
        self.assertFalse(ProductReview.objects.first().is_verified_purchase)

    def test_canceled_is_not_verified(self):
        make_order_with_product(self.author, self.product, "canceled")
        self.client.force_login(self.author)
        self.client.post(self.create_url, {"body": REVIEW_TEXT})
        self.assertFalse(ProductReview.objects.first().is_verified_purchase)

    def test_verified_check_runs_only_at_creation(self):
        """The badge is frozen: a later order never flips an existing review."""
        self.client.force_login(self.author)
        self.client.post(self.create_url, {"body": REVIEW_TEXT})
        make_order_with_product(self.author, self.product, "paid")
        self.assertFalse(ProductReview.objects.first().is_verified_purchase)

    def test_no_purchase_gate(self):
        """An authenticated user without any order may still review."""
        self.client.force_login(self.author)
        self.client.post(self.create_url, {"body": REVIEW_TEXT})
        self.assertEqual(ProductReview.objects.count(), 1)
        self.assertFalse(ProductReview.objects.first().is_verified_purchase)

    # --- ownership / IDOR -------------------------------------------------------

    def test_user_cannot_delete_another_user_s_review(self):
        review = self._review_for(self.author)
        self.client.force_login(self.stranger)
        response = self.client.post(
            reverse("catalog:review_delete", kwargs={"review_id": review.pk})
        )
        self.assertEqual(response.status_code, 404)
        self.assertTrue(ProductReview.objects.filter(pk=review.pk).exists())

    def test_unknown_review_id_deletes_yield_404(self):
        self.client.force_login(self.author)
        response = self.client.post(
            reverse("catalog:review_delete", kwargs={"review_id": 99999})
        )
        self.assertEqual(response.status_code, 404)

    def test_owner_can_delete_their_own_review(self):
        review = self._review_for(self.author)
        self.client.force_login(self.author)
        response = self.client.post(
            reverse("catalog:review_delete", kwargs={"review_id": review.pk}),
            follow=True,
        )
        self.assertEqual(ProductReview.objects.count(), 0)
        messages = [str(m) for m in response.context["messages"]]
        self.assertTrue(any("حذف" in m for m in messages))

    # --- XSS ----------------------------------------------------------------

    def test_script_payload_is_never_rendered_as_html(self):
        self._review_for(self.author, body="<script>alert(1)</script>")
        response = self.client.get(self.detail_url)
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "&lt;script&gt;")

    # --- product detail UI -------------------------------------------------------

    def test_detail_shows_reviews_with_author_and_badge(self):
        self._review_for(self.author, is_verified_purchase=True)
        response = self.client.get(self.detail_url)
        self.assertContains(response, "خریدار تأییدشده")
        self.assertContains(response, "0912***789")
        self.assertNotContains(response, "09123456789")

    def test_detail_without_reviews_shows_the_empty_state(self):
        response = self.client.get(self.detail_url)
        self.assertContains(response, "هنوز نظری برای این محصول ثبت نشده است")

    def test_detail_without_reviews_shows_anonymous_login_cta(self):
        response = self.client.get(self.detail_url)
        self.assertContains(response, "برای ثبت نظر وارد شوید")
        self.assertNotContains(response, 'id="review-body"')

    def test_detail_for_user_without_review_shows_the_form(self):
        self.client.force_login(self.stranger)
        response = self.client.get(self.detail_url)
        self.assertContains(response, 'id="review-body"')

    def test_detail_for_user_with_review_hides_form_and_shows_delete(self):
        review = self._review_for(self.author)
        self.client.force_login(self.author)
        response = self.client.get(self.detail_url)
        self.assertNotContains(response, 'name="body"')
        self.assertContains(response, "حذف نظر")
        self.assertContains(
            response,
            reverse("catalog:review_delete", kwargs={"review_id": review.pk}),
        )

    def test_stranger_s_delete_button_is_never_rendered(self):
        self._review_for(self.author)
        self.client.force_login(self.stranger)
        response = self.client.get(self.detail_url)
        self.assertContains(response, 'name="body"')
        self.assertNotContains(response, "حذف نظر")

    def test_only_the_ten_latest_reviews_are_rendered(self):
        for index in range(13):
            reviewer = User.objects.create_user(phone=f"093000000{index:02d}")
            self._review_for(reviewer, body=f"{REVIEW_TEXT} {index}")
        response = self.client.get(self.detail_url)
        self.assertEqual(len(response.context["reviews"]), 10)

    def test_review_listing_does_not_have_n_plus_one_queries(self):
        for index in range(10):
            reviewer = User.objects.create_user(phone=f"093100000{index:02d}")
            self._review_for(reviewer, body=f"{REVIEW_TEXT} {index}")

        with CaptureQueriesContext(connection) as ctx:
            self.client.get(self.detail_url)
        review_queries = [q for q in ctx.captured_queries if "productreview" in q["sql"]]
        # One query for the list (authors joined) + at most one for the
        # visitor's own review — never one per review row.
        self.assertLessEqual(len(review_queries), 2, review_queries)


class ProductReviewAdminTest(TestCase):
    """The review is registered and manageable in Django Admin."""

    def setUp(self):
        self.admin = User.objects.create_user(
            phone="09120000009", password="x", is_staff=True, is_superuser=True
        )
        self.user = User.objects.create_user(phone="09123456789")
        self.product = make_product(title="محصول ادمین")
        self.review = ProductReview.objects.create(
            user=self.user, product=self.product, body=REVIEW_TEXT
        )

    def test_changelist_is_reachable_and_lists_the_review(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("admin:catalog_productreview_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "محصول ادمین")

    def test_admin_can_delete_a_review(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("admin:catalog_productreview_changelist"),
            {
                "action": "delete_selected",
                "_selected_action": [self.review.pk],
                "post": "yes",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ProductReview.objects.count(), 0)
