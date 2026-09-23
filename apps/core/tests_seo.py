"""Phase 13B — SEO foundation tests.

Each assertion pins something a crawler (or a social crawler) actually reads:
title, meta description, canonical, robots directives, ``/robots.txt``,
``/sitemap.xml``, JSON-LD, Open Graph and image dimensions. Supplier privacy is
checked from the outside: the structured data is parsed and searched for any
supplier term.

The price/availability assertions deliberately reuse ``build_line`` — the same
business logic the page uses — so they would fail if the SEO layer ever started
calculating a price of its own.
"""

import json
import re
from decimal import Decimal
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from apps.cart.services.cart import build_line
from apps.catalog.models import Category, Product
from apps.core import seo
from apps.orders.tests import fill_cart, make_order, make_purchasable, make_user
from apps.suppliers.tests import make_product, make_supply, make_supplier

BRAND = seo.SITE_NAME
LOGO_URL = "http://testserver/static/img/logo.jpg"


# --------------------------------------------------------------------------- #
# HTML helpers — the tests read the rendered page, never the view internals.
# --------------------------------------------------------------------------- #
def title_of(html):
    match = re.search(r"<title>(.*?)</title>", html, flags=re.DOTALL)
    return match.group(1).strip() if match else None


def meta(html, name=None, prop=None):
    attribute, value = ("name", name) if name else ("property", prop)
    match = re.search(
        r'<meta %s="%s" content="([^"]*)"' % (attribute, re.escape(value)), html
    )
    return match.group(1) if match else None


def canonical_of(html):
    match = re.search(r'<link rel="canonical" href="([^"]*)"', html)
    return match.group(1) if match else None


def first_h1(html):
    """The page's h1 text (the repo mixes ZWNJ normalisations, so tests avoid
    comparing whole Persian headings; they assert structure and DB-derived text)."""
    match = re.search(r"<h1[^>]*>(.*?)</h1>", html, flags=re.DOTALL)
    return match.group(1).strip() if match else None


def json_ld_documents(html):
    """Every JSON-LD document on the page, parsed (invalid JSON fails loudly)."""
    blocks = re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', html, flags=re.DOTALL
    )
    return [json.loads(block) for block in blocks]


def json_ld_of_type(html, type_name):
    for document in json_ld_documents(html):
        if document.get("@type") == type_name:
            return document
    return None


def png_upload(name="seo.png"):
    """A real (tiny) image file, so ImageField validation is satisfied."""
    buffer = BytesIO()
    Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


class SeoPageMixin:
    """Fetch a public page and return its decoded HTML."""

    def get_html(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()


class SeoTitleTest(SeoPageMixin, TestCase):
    """Titles: descriptive, brand-suffixed and unique per page."""

    def test_homepage_title_has_brand_and_storefront(self):
        html = self.get_html(reverse("core:home"))
        self.assertEqual(title_of(html), seo.HOME_TITLE_SUBJECT)

    def test_product_list_title(self):
        html = self.get_html(reverse("catalog:product_list"))
        self.assertEqual(title_of(html), f"محصولات | {BRAND}")

    def test_product_detail_title_uses_the_product_name(self):
        product = make_product(title="گوشی هوشمند نمونه")
        html = self.get_html(
            reverse("catalog:product_detail", kwargs={"slug": product.slug})
        )
        self.assertEqual(title_of(html), f"{product.title} | {BRAND}")

    def test_category_list_title(self):
        html = self.get_html(reverse("catalog:category_list"))
        self.assertEqual(title_of(html), f"دسته‌بندی‌ها | {BRAND}")

    def test_category_detail_title_uses_the_category_name(self):
        category = Category.objects.create(name="لوازم خانگی")
        html = self.get_html(
            reverse("catalog:category_detail", kwargs={"slug": category.slug})
        )
        self.assertEqual(title_of(html), f"{category.name} | {BRAND}")

    def test_contact_title_is_unchanged(self):
        html = self.get_html(reverse("core:contact"))
        self.assertEqual(title_of(html), "تماس با Kalanology")

    def test_overlong_product_title_is_truncated_but_keeps_the_brand(self):
        product = make_product(title="کالای فوق‌العاده طولانی " * 8)
        html = self.get_html(
            reverse("catalog:product_detail", kwargs={"slug": product.slug})
        )
        title = title_of(html)
        subject = title.rsplit(" | ", 1)[0]
        self.assertTrue(title.endswith(f"| {BRAND}"))
        self.assertLessEqual(len(subject), seo.TITLE_MAX_LENGTH)

    def test_private_page_titles_are_left_alone(self):
        html = self.get_html(reverse("cart:detail"))
        self.assertEqual(title_of(html), "سبد خرید")

    def test_every_public_page_has_exactly_one_title_tag(self):
        urls = [
            reverse("core:home"),
            reverse("core:contact"),
            reverse("catalog:product_list"),
            reverse("catalog:category_list"),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.get_html(url).count("<title>"), 1)


class SeoDescriptionTest(SeoPageMixin, TestCase):
    """Meta descriptions: page-specific, snippet-sized and claim-free."""

    def test_homepage_description_uses_approved_copy_only(self):
        description = meta(self.get_html(reverse("core:home")), name="description")
        self.assertEqual(description, seo.HOME_DESCRIPTION)
        self.assertIn(BRAND, description)
        # The approved trust claims are exactly the ones that may appear.
        self.assertIn("ارسال به سراسر کشور", description)

    def test_static_pages_have_their_own_descriptions(self):
        expectations = {
            reverse("core:contact"): seo.CONTACT_DESCRIPTION,
            reverse("catalog:product_list"): seo.PRODUCT_LIST_DESCRIPTION,
            reverse("catalog:category_list"): seo.CATEGORY_LIST_DESCRIPTION,
        }
        for url, expected in expectations.items():
            with self.subTest(url=url):
                self.assertEqual(meta(self.get_html(url), name="description"), expected)

    def test_product_description_prefers_the_short_description(self):
        product = make_product(
            title="هدفون نمونه",
            short_description="توضیح کوتاه محصول",
            description="توضیح کامل و طولانی محصول",
        )
        html = self.get_html(
            reverse("catalog:product_detail", kwargs={"slug": product.slug})
        )
        self.assertEqual(meta(html, name="description"), product.short_description)

    def test_product_description_falls_back_to_the_full_description(self):
        product = make_product(description="توضیح کامل محصول بدون توضیح کوتاه")
        html = self.get_html(
            reverse("catalog:product_detail", kwargs={"slug": product.slug})
        )
        self.assertEqual(meta(html, name="description"), product.description)

    def test_product_description_fallback_is_controlled_and_accurate(self):
        product = make_product(title="کالای بدون توضیح")
        html = self.get_html(
            reverse("catalog:product_detail", kwargs={"slug": product.slug})
        )
        description = meta(html, name="description")
        self.assertIn(product.title, description)
        self.assertIn(BRAND, description)

    def test_description_strips_html(self):
        product = make_product(short_description="<b>متن پررنگ</b> محصول")
        html = self.get_html(
            reverse("catalog:product_detail", kwargs={"slug": product.slug})
        )
        self.assertEqual(meta(html, name="description"), "متن پررنگ محصول")

    def test_category_description_is_used(self):
        category = Category.objects.create(
            name="دسته دارای توضیح", description="توضیح دسته‌بندی نمونه"
        )
        html = self.get_html(
            reverse("catalog:category_detail", kwargs={"slug": category.slug})
        )
        self.assertEqual(meta(html, name="description"), category.description)

    def test_category_description_fallback_names_the_category(self):
        category = Category.objects.create(name="دسته بدون توضیح")
        html = self.get_html(
            reverse("catalog:category_detail", kwargs={"slug": category.slug})
        )
        self.assertIn(category.name, meta(html, name="description"))

    def test_descriptions_stay_within_snippet_length(self):
        product = make_product(description="جمله بسیار طولانی برای آزمون. " * 40)
        category = Category.objects.create(name="دسته", description="متن " * 200)
        urls = [
            reverse("core:home"),
            reverse("core:contact"),
            reverse("catalog:product_list"),
            reverse("catalog:category_list"),
            reverse("catalog:product_detail", kwargs={"slug": product.slug}),
            reverse("catalog:category_detail", kwargs={"slug": category.slug}),
        ]
        for url in urls:
            with self.subTest(url=url):
                description = meta(self.get_html(url), name="description")
                self.assertTrue(description)
                self.assertLessEqual(len(description), seo.DESCRIPTION_MAX_LENGTH)

    def test_no_unsupported_claims_in_any_description(self):
        urls = [
            reverse("core:home"),
            reverse("core:contact"),
            reverse("catalog:product_list"),
            reverse("catalog:category_list"),
        ]
        forbidden = ("تضمین", "ارزان‌ترین", "بهترین", "سریع‌ترین", "ارسال قطعی", "۴۸ ساعت")
        for url in urls:
            description = meta(self.get_html(url), name="description")
            for claim in forbidden:
                with self.subTest(url=url, claim=claim):
                    self.assertNotIn(claim, description)


class SeoCanonicalTest(SeoPageMixin, TestCase):
    """Canonical URLs: absolute, self-referencing, query-less except pagination."""

    def test_homepage_canonical_is_absolute_and_bare(self):
        self.assertEqual(
            canonical_of(self.get_html(reverse("core:home"))), "http://testserver/"
        )

    def test_product_list_canonical(self):
        html = self.get_html(reverse("catalog:product_list"))
        self.assertEqual(canonical_of(html), "http://testserver/products/")

    def test_product_detail_canonical_matches_its_own_url(self):
        product = make_product(title="کالای کنونیکال")
        url = reverse("catalog:product_detail", kwargs={"slug": product.slug})
        self.assertEqual(canonical_of(self.get_html(url)), f"http://testserver{url}")

    def test_category_detail_canonical_matches_its_own_url(self):
        category = Category.objects.create(name="دسته کنونیکال")
        url = reverse("catalog:category_detail", kwargs={"slug": category.slug})
        self.assertEqual(canonical_of(self.get_html(url)), f"http://testserver{url}")

    def _fill_two_pages(self):
        for index in range(15):
            make_product(title=f"کالای صفحه‌بندی {index}")

    def test_pagination_page_two_canonicalises_to_itself(self):
        self._fill_two_pages()
        html = self.get_html(f"{reverse('catalog:product_list')}?page=2")
        self.assertEqual(canonical_of(html), "http://testserver/products/?page=2")

    def test_pagination_first_page_canonical_has_no_query(self):
        html = self.get_html(f"{reverse('catalog:product_list')}?page=1")
        self.assertEqual(canonical_of(html), "http://testserver/products/")

    def test_unrelated_query_parameters_never_reach_the_canonical(self):
        html = self.get_html(f"{reverse('catalog:product_list')}?utm_source=telegram")
        self.assertEqual(canonical_of(html), "http://testserver/products/")

    def test_junk_page_parameter_never_reaches_the_canonical(self):
        html = self.get_html(f"{reverse('catalog:product_list')}?page=x")
        self.assertEqual(canonical_of(html), "http://testserver/products/")

    def test_every_public_page_declares_a_canonical(self):
        urls = [
            reverse("core:home"),
            reverse("core:contact"),
            reverse("catalog:product_list"),
            reverse("catalog:category_list"),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertTrue(canonical_of(self.get_html(url)))


class SeoRobotsMetaTest(SeoPageMixin, TestCase):
    """Public pages are indexable; thin/private screens are ``noindex, follow``."""

    def test_public_pages_are_indexable(self):
        urls = [
            reverse("core:home"),
            reverse("core:contact"),
            reverse("catalog:product_list"),
            reverse("catalog:category_list"),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(
                    meta(self.get_html(url), name="robots"), seo.INDEX_ROBOTS
                )

    def test_cart_is_noindex(self):
        html = self.get_html(reverse("cart:detail"))
        self.assertEqual(meta(html, name="robots"), seo.NOINDEX_ROBOTS)

    def test_login_is_noindex(self):
        html = self.get_html(reverse("accounts:login"))
        self.assertEqual(meta(html, name="robots"), seo.NOINDEX_ROBOTS)

    def test_otp_verification_is_noindex(self):
        session = self.client.session
        session["otp_phone"] = "09120000009"
        session.save()
        html = self.get_html(reverse("accounts:verify"))
        self.assertEqual(meta(html, name="robots"), seo.NOINDEX_ROBOTS)

    def test_order_pages_are_noindex(self):
        user = make_user()
        self.client.force_login(user)
        order = make_order(user)
        urls = [
            reverse("orders:order_list"),
            reverse("orders:detail", kwargs={"number": order.number}),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(
                    meta(self.get_html(url), name="robots"), seo.NOINDEX_ROBOTS
                )

    def test_checkout_is_noindex(self):
        user = make_user()
        self.client.force_login(user)
        product, _supplier, _supply = make_purchasable()
        fill_cart(self.client, product)
        html = self.get_html(reverse("orders:checkout"))
        self.assertEqual(meta(html, name="robots"), seo.NOINDEX_ROBOTS)


class RobotsTxtTest(TestCase):
    """``/robots.txt`` keeps crawlers away from private and transactional routes."""

    def setUp(self):
        self.response = self.client.get(reverse("core:robots_txt"))
        self.body = self.response.content.decode()

    def test_served_as_plain_text(self):
        self.assertEqual(self.response.status_code, 200)
        self.assertTrue(self.response["Content-Type"].startswith("text/plain"))

    def test_allows_the_public_site(self):
        self.assertIn("User-agent: *", self.body)
        self.assertIn("Allow: /", self.body)

    def test_disallows_every_private_prefix(self):
        for path in seo.DISALLOWED_PATH_PREFIXES:
            with self.subTest(path=path):
                self.assertIn(f"Disallow: {path}", self.body)

    def test_admin_is_disallowed(self):
        self.assertIn("Disallow: /admin/", self.body)

    def test_advertises_the_sitemap_with_an_absolute_url(self):
        self.assertIn("Sitemap: http://testserver/sitemap.xml", self.body)


class SitemapTest(TestCase):
    """``/sitemap.xml`` lists exactly the public, active content."""

    def setUp(self):
        self.category = Category.objects.create(name="دسته فعال")
        self.product = make_product(title="محصول فعال")
        self.response = self.client.get(reverse("sitemap"))
        self.body = self.response.content.decode()

    def sitemap_body(self):
        return self.client.get(reverse("sitemap")).content.decode()

    def test_served_as_xml(self):
        self.assertEqual(self.response.status_code, 200)
        self.assertIn("xml", self.response["Content-Type"])

    def test_static_public_pages_are_listed(self):
        for url in (
            reverse("core:home"),
            reverse("catalog:product_list"),
            reverse("catalog:category_list"),
            reverse("core:contact"),
        ):
            with self.subTest(url=url):
                self.assertIn(f"<loc>http://testserver{url}</loc>", self.body)

    def test_active_product_is_listed(self):
        url = reverse("catalog:product_detail", kwargs={"slug": self.product.slug})
        self.assertIn(f"<loc>http://testserver{url}</loc>", self.body)

    def test_active_category_is_listed(self):
        url = reverse("catalog:category_detail", kwargs={"slug": self.category.slug})
        self.assertIn(f"<loc>http://testserver{url}</loc>", self.body)

    def test_lastmod_comes_from_the_models(self):
        self.assertIn("<lastmod>", self.body)
        self.assertIn(self.product.updated_at.strftime("%Y-%m-%d"), self.body)

    def test_inactive_product_is_not_listed(self):
        hidden = make_product(title="محصول غیرفعال سایتمپ")
        Product.objects.filter(pk=hidden.pk).update(is_active=False)
        url = reverse("catalog:product_detail", kwargs={"slug": hidden.slug})
        self.assertNotIn(url, self.sitemap_body())

    def test_inactive_category_is_not_listed(self):
        hidden = Category.objects.create(name="دسته غیرفعال سایتمپ")
        Category.objects.filter(pk=hidden.pk).update(is_active=False)
        url = reverse("catalog:category_detail", kwargs={"slug": hidden.slug})
        self.assertNotIn(url, self.sitemap_body())

    def test_private_routes_are_not_listed(self):
        for url in (
            reverse("cart:detail"),
            reverse("accounts:login"),
            reverse("accounts:verify"),
            reverse("orders:checkout"),
            reverse("orders:order_list"),
        ):
            with self.subTest(url=url):
                self.assertNotIn(url, self.body)

    def test_no_supplier_internals_leak_into_the_sitemap(self):
        supplier = make_supplier(name="تأمین‌کننده محرمانه سایتمپ")
        make_supply(self.product, supplier, external_id="SKU-SITEMAP-1")
        body = self.sitemap_body()
        self.assertNotIn(supplier.name, body)
        self.assertNotIn("SKU-SITEMAP-1", body)


class SeoHeadingTest(SeoPageMixin, TestCase):
    """Every public page has exactly one h1 naming its subject."""

    def test_homepage_has_a_single_h1(self):
        html = self.get_html(reverse("core:home"))
        self.assertEqual(html.count("<h1"), 1)
        self.assertIn('id="home-hero-title"', html)

    def test_product_list_h1_names_the_listing(self):
        html = self.get_html(reverse("catalog:product_list"))
        self.assertEqual(html.count("<h1"), 1)
        self.assertEqual(first_h1(html), "محصولات")

    def test_product_detail_h1_is_the_product_name(self):
        product = make_product(title="کالای سرتیتر")
        html = self.get_html(
            reverse("catalog:product_detail", kwargs={"slug": product.slug})
        )
        self.assertEqual(html.count("<h1"), 1)
        self.assertEqual(first_h1(html), product.title)

    def test_category_list_h1_is_present(self):
        html = self.get_html(reverse("catalog:category_list"))
        self.assertEqual(html.count("<h1"), 1)
        heading = first_h1(html)
        # ZWNJ-insensitive on purpose: assert the words, not one normalisation.
        self.assertIn("دسته", heading)
        self.assertIn("بندی", heading)

    def test_category_detail_h1_is_the_category_name(self):
        category = Category.objects.create(name="دسته سرتیتر")
        html = self.get_html(
            reverse("catalog:category_detail", kwargs={"slug": category.slug})
        )
        self.assertEqual(html.count("<h1"), 1)
        self.assertEqual(first_h1(html), category.name)

    def test_every_public_page_has_exactly_one_h1(self):
        product = make_product(title="کالای تک‌سرتیتر")
        category = Category.objects.create(name="دسته تک‌سرتیتر")
        urls = [
            reverse("core:home"),
            reverse("core:contact"),
            reverse("catalog:product_list"),
            reverse("catalog:category_list"),
            reverse("catalog:product_detail", kwargs={"slug": product.slug}),
            reverse("catalog:category_detail", kwargs={"slug": category.slug}),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.get_html(url).count("<h1"), 1)
