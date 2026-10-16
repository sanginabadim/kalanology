"""Phase 0 tests — core application (foundation)."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.cart.services.cart import build_line
from apps.catalog.models import Category, Product
from apps.catalog.views import ProductCard
from apps.core.templatetags.formatting import money
from apps.suppliers.tests import make_supply, make_supplier


class DjangoCheckTest(SimpleTestCase):
    """`python manage.py check` must finish without errors."""

    def test_django_check_without_errors(self):
        call_command("check")


class HomePageTest(TestCase):
    """The foundation home page renders with the expected base fragments."""

    def setUp(self):
        self.response = self.client.get(reverse("core:home"))

    def test_home_page_returns_200(self):
        self.assertEqual(self.response.status_code, 200)

    def test_home_has_data_bs_theme_attribute(self):
        self.assertContains(self.response, "data-bs-theme")

    def test_home_uses_persian_lang_and_rtl(self):
        self.assertContains(self.response, 'lang="fa"')
        self.assertContains(self.response, 'dir="rtl"')

    def test_theme_toggle_exists(self):
        self.assertContains(self.response, "theme-toggle")

    def test_theme_js_loaded(self):
        self.assertContains(self.response, "theme.js")

    def test_main_js_loaded(self):
        self.assertContains(self.response, "main.js")

    def test_style_css_loaded(self):
        self.assertContains(self.response, "style.css")


class StyleSheetTest(SimpleTestCase):
    """The core stylesheet defines the required theme variables."""

    def test_style_css_contains_theme_variables(self):
        css_path = Path(settings.BASE_DIR) / "static" / "css" / "style.css"
        content = css_path.read_text(encoding="utf-8")
        self.assertIn("--brand-primary", content)
        self.assertIn("--bg-body", content)


class NotFoundPageTest(TestCase):
    """Custom 404 page is served for unknown URLs."""

    @override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver"])
    def test_unknown_url_returns_404_with_custom_page(self):
        response = self.client.get("/nonexistent-page/")
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "صفحه پیدا نشد", status_code=404)


class ContactPageTest(TestCase):
    """Phase 9-B — the public contact page renders the Kalanology contact info."""

    def setUp(self):
        self.response = self.client.get(reverse("core:contact"))

    def test_contact_page_returns_200_for_anonymous(self):
        self.assertEqual(self.response.status_code, 200)

    def test_contact_title_rendered(self):
        self.assertContains(self.response, "تماس با Kalanology")

    def test_contact_body_rendered(self):
        self.assertContains(self.response, "برای ارتباط با ما می‌توانید از راه‌های زیر استفاده کنید")
        self.assertContains(self.response, "شماره‌های تماس")

    def test_contact_phone_numbers_rendered_and_clickable(self):
        self.assertContains(self.response, 'href="tel:09303136823"')
        self.assertContains(self.response, 'href="tel:09215794881"')

    def test_contact_instagram_link_rendered(self):
        self.assertContains(
            self.response, "https://www.instagram.com/kalanology?stkn=dXFod3F4ZWVrcXhw"
        )

    def test_contact_telegram_channel_link_rendered(self):
        self.assertContains(self.response, "https://t.me/kalanology")

    def test_contact_telegram_admin_rendered(self):
        self.assertContains(self.response, "@sanginabadim")

    def test_external_links_are_secured(self):
        self.assertContains(self.response, 'rel="noopener noreferrer"')


class NavbarTest(TestCase):
    """Phase 9-B — the responsive navbar shows the right links per auth state."""

    def test_anonymous_sees_login_link(self):
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, reverse("accounts:login"))
        self.assertContains(response, "ورود")

    def test_anonymous_does_not_see_logout_form(self):
        response = self.client.get(reverse("core:home"))
        self.assertNotContains(response, 'action="%s"' % reverse("accounts:logout"))

    def test_authenticated_sees_phone(self):
        user = User.objects.create_user(phone="09120000001")
        self.client.force_login(user)
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, "09120000001")

    def test_authenticated_sees_logout_form_with_csrf(self):
        user = User.objects.create_user(phone="09120000001")
        self.client.force_login(user)
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, 'action="%s"' % reverse("accounts:logout"))
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        # Logout must stay POST — never a GET link.
        self.assertNotContains(
            response, 'href="%s"' % reverse("accounts:logout")
        )

    def test_anonymous_does_not_see_my_orders(self):
        response = self.client.get(reverse("core:home"))
        self.assertNotContains(response, "سفارش‌های من")

    def test_authenticated_sees_my_orders(self):
        user = User.objects.create_user(phone="09120000001")
        self.client.force_login(user)
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, "سفارش‌های من")

    def test_core_links_present(self):
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, reverse("cart:detail"))
        self.assertContains(response, reverse("catalog:category_list"))
        self.assertContains(response, reverse("core:contact"))

    def test_logo_rendered_with_alt(self):
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, 'alt="لوگوی Kalanology"')


# =============================================================================
# Phase 12 — Homepage storefront (hero, trust card, featured, newest, categories)
# =============================================================================


class HomePageStructureTest(TestCase):
    """The homepage serves 200 from the right template with the expected keys."""

    def setUp(self):
        self.response = self.client.get(reverse("core:home"))

    def test_home_returns_200_and_uses_home_template(self):
        self.assertEqual(self.response.status_code, 200)
        self.assertTemplateUsed(self.response, "home.html")

    def test_home_context_exposes_storefront_keys(self):
        for key in ("featured_cards", "newest_cards", "categories"):
            self.assertIn(key, self.response.context)

    def test_home_hero_shows_brand_logo_and_ctas(self):
        """Phase 12A: the hero is the brand logo, followed by the two CTAs."""
        hero = self._hero_markup(self.response.content.decode())
        self.assertIn("brand-logo--hero", hero)
        self.assertIn("img/logo.jpg", hero)
        self.assertContains(self.response, "مشاهده محصولات")
        self.assertContains(self.response, "دسته‌بندی‌ها")

    @staticmethod
    def _hero_markup(content):
        """The hero section only: its heading up to its own closing tag.

        The closing tag is the boundary — not the trust card, which now sits
        further down the page, after the featured products.
        """
        start = content.index('id="home-hero-title"')
        return content[start : content.index("</section>", start)]

    def test_home_brand_name_renders_under_the_logo(self):
        """Phase 12A: «کالانولوژی» sits directly under the enlarged logo."""
        content = self.response.content.decode()
        hero = self._hero_markup(content)
        # Exactly one h1 on the whole page: the visually hidden brand heading.
        self.assertEqual(content.count("<h1"), 1)
        self.assertIn('class="home-hero__brand"', hero)
        self.assertIn("کالانولوژی", hero)
        self.assertLess(hero.index("brand-logo--hero"), hero.index("home-hero__brand"))

    def test_home_hero_marketing_copy_removed(self):
        """Phase 12A: the old hero copy is gone from the whole page."""
        content = self.response.content.decode()
        self.assertNotIn("فروشگاه آنلاین چند تأمین‌کننده", content)
        self.assertNotIn(
            "یک بستر عمومی و قابل توسعه برای فروشگاه‌های آنلاین با چند تأمین‌کننده.",
            content,
        )

    def test_home_hero_has_no_foundation_debug_wording(self):
        self.assertNotContains(self.response, "فقط برای تست")
        self.assertNotContains(self.response, "پایه‌های پروژه")
        self.assertNotContains(self.response, "refresh")

    def test_sections_appear_in_approved_order(self):
        """Hero → Featured → Trust card → Newest → Categories, no CTA band."""
        Product.objects.create(title="محصول ویژه ترتیب", is_featured=True)
        Product.objects.create(title="محصول جدید ترتیب")
        Category.objects.create(name="دسته ترتیب")

        content = self.client.get(reverse("core:home")).content.decode()
        # Markers are element IDs/classes, not visible words: the SEO meta
        # description legitimately names the sections, so raw words would match
        # inside <head> before the body.
        markers = [
            'id="home-hero-title"',  # hero
            'id="home-featured-title"',  # featured
            "trust-mark",  # trust card (now after featured)
            'id="home-newest-title"',  # newest
            'id="home-categories-title"',  # categories
        ]
        positions = [content.index(marker) for marker in markers]
        self.assertEqual(positions, sorted(positions))


class HomeBrandingTest(TestCase):
    """Slogan and the approved safe claims only — deferred claims absent."""

    def setUp(self):
        self.response = self.client.get(reverse("core:home"))

    def test_brand_name_and_slogan_present(self):
        self.assertContains(self.response, "کالانولوژی")
        self.assertContains(self.response, "کالانولوژی؛ علمِ یک انتخاب خوب")

    def test_safe_claims_present(self):
        self.assertContains(self.response, "ارسال به سراسر کشور")
        self.assertContains(self.response, "پشتیبانی پاسخ‌گو")
        self.assertContains(self.response, "خرید مطمئن")

    def test_deferred_claims_absent(self):
        self.assertNotContains(self.response, "۴۸ ساعت")
        self.assertNotContains(self.response, "ضمانت اصالت کالا")
        self.assertNotContains(self.response, "ارسال سریع")
        self.assertNotContains(self.response, "تحویل سریع")

    def test_no_carousel_in_home_markup(self):
        """The hero/trust card are static markup — no carousel behavior."""
        content = self.response.content.decode()
        home_marker = content.index('id="home-hero-title"')
        self.assertNotIn("carousel", content[home_marker:])


class HomeFeaturedProductsTest(TestCase):
    """Featured section: active + is_featured, max 8, hidden when empty."""

    def get_home(self):
        return self.client.get(reverse("core:home"))

    def test_featured_products_appear_in_section(self):
        product = Product.objects.create(title="کالای ویژه نمایشی", is_featured=True)
        response = self.get_home()
        self.assertContains(response, "محصولات ویژه")
        self.assertContains(response, "کالای ویژه نمایشی")
        self.assertIn(product, [c.product for c in response.context["featured_cards"]])

    def test_inactive_featured_product_excluded(self):
        Product.objects.create(title="ویژه غیرفعال", is_featured=True, is_active=False)
        response = self.get_home()
        self.assertNotContains(response, "ویژه غیرفعال")
        self.assertEqual(list(response.context["featured_cards"]), [])

    def test_featured_maximum_eight(self):
        for index in range(10):
            Product.objects.create(title=f"ویژه شماره {index}", is_featured=True)
        response = self.get_home()
        self.assertEqual(len(response.context["featured_cards"]), 8)

    def test_featured_section_hidden_when_empty(self):
        Product.objects.create(title="محصول معمولی تنها")  # active but not featured
        response = self.get_home()
        # The SEO meta description legitimately names the sections, so the
        # assertion targets the section heading itself.
        self.assertNotContains(response, 'id="home-featured-title"')
        self.assertEqual(list(response.context["featured_cards"]), [])

    def test_price_equals_cart_build_line(self):
        product = Product.objects.create(
            title="کالای قیمت‌دار ویژه",
            is_featured=True,
            selling_price=Decimal("100000"),
        )
        make_supply(product, make_supplier())

        expected = build_line(product, 1)
        self.assertTrue(expected.is_available)

        response = self.get_home()
        self.assertContains(response, money(expected.unit_price))

    def test_unavailable_product_shows_sold_out(self):
        Product.objects.create(title="کالای بدون تأمین", is_featured=True)
        response = self.get_home()
        self.assertContains(response, "ناموجود")

    def test_cards_reuse_catalog_product_card(self):
        """The homepage must reuse ProductCard + build_line, not a new ruleset."""
        product = Product.objects.create(title="کارت مشترک ویژه", is_featured=True)
        response = self.get_home()
        card = response.context["featured_cards"][0]
        self.assertIsInstance(card, ProductCard)
        self.assertEqual(card, ProductCard(product, build_line(product, 1)))


class HomeNewestProductsTest(TestCase):
    """Newest section: ordering, featured excluded, max 8, hidden when empty."""

    def get_home(self):
        return self.client.get(reverse("core:home"))

    def test_newest_ordered_by_created_at_desc_then_pk(self):
        base = timezone.now()
        old = Product.objects.create(title="قدیمی‌ترین کالا")
        mid = Product.objects.create(title="میانی‌ترین کالا")
        new = Product.objects.create(title="تازه‌ترین کالا")
        Product.objects.filter(pk=old.pk).update(created_at=base - timedelta(days=3))
        Product.objects.filter(pk=mid.pk).update(created_at=base - timedelta(days=1))
        Product.objects.filter(pk=new.pk).update(created_at=base - timedelta(days=2))
        tie_first = Product.objects.create(title="هم‌زمان اول")
        tie_second = Product.objects.create(title="هم‌زمان دوم")
        Product.objects.filter(pk__in=[tie_first.pk, tie_second.pk]).update(
            created_at=base
        )

        response = self.get_home()
        titles = [c.product.title for c in response.context["newest_cards"]]
        self.assertEqual(
            titles,
            [
                "هم‌زمان دوم",
                "هم‌زمان اول",
                "میانی‌ترین کالا",
                "تازه‌ترین کالا",
                "قدیمی‌ترین کالا",
            ],
        )

    def test_featured_products_excluded_from_newest(self):
        featured = Product.objects.create(title="ویژه فقط در ویژه", is_featured=True)
        normal = Product.objects.create(title="معمولی فقط در جدیدترین")
        response = self.get_home()

        newest_products = [c.product for c in response.context["newest_cards"]]
        self.assertNotIn(featured, newest_products)
        self.assertIn(normal, newest_products)

        # Both sections render; each product appears under its own section only.
        self.assertContains(response, "محصولات ویژه")
        self.assertContains(response, "جدیدترین محصولات")
        self.assertContains(response, "معمولی فقط در جدیدترین")

    def test_inactive_products_excluded_from_newest(self):
        Product.objects.create(title="جدیدترین غیرفعال", is_active=False)
        response = self.get_home()
        self.assertNotContains(response, "جدیدترین غیرفعال")
        self.assertEqual(list(response.context["newest_cards"]), [])

    def test_newest_maximum_eight(self):
        for index in range(10):
            Product.objects.create(title=f"جدید شماره {index}")
        response = self.get_home()
        self.assertEqual(len(response.context["newest_cards"]), 8)

    def test_newest_section_hidden_when_empty(self):
        Product.objects.create(title="فقط ویژه", is_featured=True)
        response = self.get_home()
        # The SEO meta description legitimately names the sections, so the
        # assertion targets the section heading itself.
        self.assertNotContains(response, 'id="home-newest-title"')
        self.assertEqual(list(response.context["newest_cards"]), [])


class HomeCategoriesTest(TestCase):
    """Categories: root-only, active-only, ordering, max 8, badges, empty state."""

    def get_home(self):
        return self.client.get(reverse("core:home"))

    def test_root_categories_only_in_context(self):
        root = Category.objects.create(name="ریشه نمایشی")
        Category.objects.create(name="فرزند پنهان", parent=root)
        response = self.get_home()
        self.assertEqual([c.pk for c in response.context["categories"]], [root.pk])

    def test_children_rendered_as_badges(self):
        root = Category.objects.create(name="ریشه با فرزند")
        Category.objects.create(name="فرزند نمایشی", parent=root)
        response = self.get_home()
        self.assertContains(response, "ریشه با فرزند")
        self.assertContains(response, "فرزند نمایشی")
        self.assertContains(
            response, 'class="badge text-bg-secondary text-decoration-none"'
        )

    def test_inactive_root_category_excluded(self):
        Category.objects.create(name="ریشه غیرفعال", is_active=False)
        response = self.get_home()
        self.assertNotContains(response, "ریشه غیرفعال")
        self.assertEqual(list(response.context["categories"]), [])

    def test_inactive_child_not_rendered_as_badge(self):
        root = Category.objects.create(name="ریشه سالم")
        Category.objects.create(name="فرزند غیرفعال", parent=root, is_active=False)
        response = self.get_home()
        self.assertNotContains(response, "فرزند غیرفعال")

    def test_categories_ordered_by_sort_order_name_pk(self):
        Category.objects.create(name="ب", sort_order=2)
        Category.objects.create(name="الف", sort_order=1)
        Category.objects.create(name="پیش‌فرض", sort_order=1)  # ties with الف → name
        response = self.get_home()
        names = [c.name for c in response.context["categories"]]
        self.assertEqual(names, ["الف", "پیش‌فرض", "ب"])

    def test_categories_maximum_eight(self):
        for index in range(10):
            Category.objects.create(name=f"دسته {index}")
        response = self.get_home()
        self.assertEqual(len(response.context["categories"]), 8)

    def test_description_truncated_to_120_chars(self):
        category = Category.objects.create(
            name="دسته با توضیح بلند",
            description="توضیح بسیار بلند برای آزمون " * 10,
        )
        response = self.get_home()
        rendered = response.content.decode()
        self.assertNotIn(category.description, rendered)  # full text never rendered
        self.assertIn("توضیح بسیار بلند برای آزمون", rendered)

    def test_empty_state_renders_and_hides_section(self):
        response = self.get_home()
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "مشاهده همه دسته‌بندی‌ها")
        self.assertEqual(list(response.context["categories"]), [])


class HomeEmptyDatabaseTest(TestCase):
    """A brand-new install (no products, no categories) still renders the home."""

    def test_empty_database_renders_homepage(self):
        response = self.client.get(reverse("core:home"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "brand-logo--hero")
        self.assertContains(response, "img/logo.jpg")
        self.assertNotContains(response, "فروشگاه آنلاین چند تأمین‌کننده")
        self.assertContains(response, "کالانولوژی؛ علمِ یک انتخاب خوب")
        # The SEO meta description legitimately names the sections, so the
        # empty-state assertions target the section headings themselves.
        self.assertNotContains(response, 'id="home-featured-title"')
        self.assertNotContains(response, 'id="home-newest-title"')
        self.assertNotContains(response, "مشاهده همه دسته‌بندی‌ها")


class HomeSupplierPrivacyTest(TestCase):
    """No supplier internals may ever appear in the public homepage HTML."""

    def test_supplier_internal_data_not_exposed(self):
        product = Product.objects.create(
            title="محصول دارای تأمین‌کننده",
            is_featured=True,
            selling_price=Decimal("5000"),
        )
        supplier = make_supplier(name="تأمین‌کننده فوق محرمانه الف")
        supply = make_supply(
            product,
            supplier,
            supplier_cost=Decimal("987654321"),
            external_id="SKU-HOMEPAGE-7734",
        )

        response = self.client.get(reverse("core:home"))
        self.assertEqual(response.status_code, 200)

        # The card itself renders (data flows through the shared logic)…
        self.assertContains(response, "محصول دارای تأمین‌کننده")
        # …but no supplier internals leak into the HTML.
        self.assertNotContains(response, supplier.name)
        self.assertNotContains(response, supply.external_id)
        self.assertNotContains(response, "987654321")
        self.assertNotContains(response, "تأمین‌کننده فوق محرمانه")


class HomeSeeAllLinksResponsiveTest(TestCase):
    """Phase 12A — the section see-all links are mobile-only.

    On desktop (>= lg) the navbar is expanded and already links «محصولات» and
    «دسته‌بندی‌ها», so the in-section links are hidden there and shown inside the
    mobile hamburger menu. Django's test client cannot evaluate CSS media
    queries, so this asserts the responsive utility contract (d-lg-none, the
    same lg breakpoint the navbar itself collapses at) that produces that
    visibility in a browser.
    """

    @staticmethod
    def _hero_markup(content):
        """The hero section only: its heading up to its own closing tag."""
        start = content.index('id="home-hero-title"')
        return content[start : content.index("</section>", start)]

    @staticmethod
    def _anchor_tags(content, label):
        """Every opening <a> tag whose text carries ``label``."""
        tags = []
        start = 0
        while True:
            try:
                marker = content.index(label, start)
            except ValueError:
                return tags
            tag_start = content.rindex("<a ", 0, marker)
            tags.append(content[tag_start : content.index(">", tag_start)])
            start = marker + len(label)

    def setUp(self):
        Product.objects.create(title="کالای ویژه لینک", is_featured=True)
        Product.objects.create(title="کالای جدید لینک")
        Category.objects.create(name="دسته لینک")
        self.content = self.client.get(reverse("core:home")).content.decode()

    def test_every_see_all_link_is_hidden_on_desktop(self):
        # One per rendered section: featured and newest.
        self.assertEqual(len(self._anchor_tags(self.content, "مشاهده همه محصولات")), 2)
        for label in ("مشاهده همه محصولات", "مشاهده همه دسته‌بندی‌ها"):
            for tag in self._anchor_tags(self.content, label):
                self.assertIn("d-lg-none", tag, label)

    def test_see_all_links_reuse_the_existing_catalog_urls(self):
        for tag in self._anchor_tags(self.content, "مشاهده همه محصولات"):
            self.assertIn(reverse("catalog:product_list"), tag)
        for tag in self._anchor_tags(self.content, "مشاهده همه دسته‌بندی‌ها"):
            self.assertIn(reverse("catalog:category_list"), tag)

    def test_hero_ctas_are_not_responsive_hidden(self):
        """Only the in-section see-all links are mobile-only; the hero CTAs stay."""
        hero = self._hero_markup(self.content)
        for label in ("مشاهده محصولات", "دسته‌بندی‌ها"):
            tags = self._anchor_tags(hero, label)
            self.assertEqual(len(tags), 1, label)
            self.assertNotIn("d-lg-none", tags[0], label)


class HomeQueryBudgetTest(TestCase):
    """A populated homepage stays within the ~9–10 query budget (generous cap)."""

    def test_populated_homepage_query_count(self):
        supplier = make_supplier()
        for index in range(8):
            featured = Product.objects.create(title=f"ویژه {index}", is_featured=True)
            make_supply(featured, supplier)
            Product.objects.create(title=f"جدید {index}")
        for index in range(8):
            root = Category.objects.create(name=f"دسته {index}")
            Category.objects.create(name=f"فرزند {index}", parent=root)

        # Warm any one-off session/auth queries, then measure the page render.
        self.client.get(reverse("core:home"))
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(reverse("core:home"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["featured_cards"]), 8)
        # Deliberately generous upper bound — the goal is "no N+1", not an
        # exact count that breaks on innocent template tweaks.
        self.assertLessEqual(len(ctx.captured_queries), 20)


class FooterEnamadTest(TestCase):
    """The official Enamad trust seal in the shared footer (base.html).

    The seal lives in the brand column so the 3-column footer grid stays
    untouched. Dimensions (125x136) are provisional until the official
    artwork is inspected in a browser.
    """

    VERIFY_PATH = "trustseal.enamad.ir/?id=8024032"
    SEAL_PATH = "trustseal.enamad.ir/logo.aspx?id=8024032"

    @staticmethod
    def _enamad_anchor(content):
        """The <a> opening tag of the Enamad seal **inside <footer>** only.

        The seal now also renders on the homepage (inside <main>), which
        precedes <footer> in the DOM — so the search must be scoped to the
        footer, otherwise the homepage anchor would be the one checked.
        """
        start = content.index("<footer")
        seal = content.index("trustseal.enamad.ir", start)
        tag_start = content.rindex("<a ", start, seal)
        return content[tag_start : content.index(">", tag_start)]

    def setUp(self):
        self.content = self.client.get(reverse("core:home")).content.decode()

    def test_footer_contains_enamad_verification_link(self):
        self.assertIn(self.VERIFY_PATH, self.content)

    def test_footer_contains_enamad_seal_image(self):
        self.assertIn(self.SEAL_PATH, self.content)
        self.assertIn('alt="نماد اعتماد الکترونیکی کالانولوژی"', self.content)

    def test_enamad_link_opens_in_new_tab_with_referrer_policy(self):
        tag = self._enamad_anchor(self.content)
        self.assertIn('target="_blank"', tag)
        self.assertIn('referrerpolicy="origin"', tag)
        # Per the official Enamad notice, rel="noopener noreferrer" must NOT
        # be present on the seal link — it may prevent the seal from showing.
        self.assertNotIn("noopener", tag)

    def test_enamad_link_preserves_referrer_policy(self):
        tag = self._enamad_anchor(self.content)
        self.assertIn('referrerpolicy="origin"', tag)


class HomeEnamadSealTest(TestCase):
    """The homepage Enamad seal inside the existing trust card (home.html).

    One clickable seal only (no second CTA), URLs/Code copied verbatim from
    base.html, and the artwork ratio left to the existing
    ``.footer-trust__seal`` CSS (no width/height asserted: the true artwork
    size is unverified).
    """

    VERIFY_PATH = "trustseal.enamad.ir/?id=8024032"
    SEAL_PATH = "trustseal.enamad.ir/logo.aspx?id=8024032"
    TITLE = "با اطمینان بیشتری خرید کنید"
    DESCRIPTION = (
        "هویت و اطلاعات فروشگاه کالانولوژی را می‌توانید از طریق نماد اعتماد "
        "الکترونیکی در سایت اینماد بررسی کنید."
    )
    ARIA_LABEL = "مشاهده نماد اعتماد الکترونیکی کالانولوژی در سایت اینماد"
    ALT = "نماد اعتماد الکترونیکی کالانولوژی"

    @staticmethod
    def _home_seal_anchor(content):
        """The Enamad <a> opening tag in <main> (before the <footer> copy)."""
        seal = content.index("trustseal.enamad.ir")
        tag_start = content.rindex("<a ", 0, seal)
        return content[tag_start : content.index(">", tag_start)]

    def setUp(self):
        self.content = self.client.get(reverse("core:home")).content.decode()

    def test_home_contains_official_enamad_urls(self):
        self.assertIn(self.VERIFY_PATH, self.content)
        self.assertIn(self.SEAL_PATH, self.content)

    def test_home_seal_link_is_safe_and_policy_carrying(self):
        tag = self._home_seal_anchor(self.content)
        self.assertIn('target="_blank"', tag)
        self.assertIn('referrerpolicy="origin"', tag)
        # Official Enamad notice: rel must be absent — but only checked on
        # this seal link; other links on the page are out of scope here.
        self.assertNotIn("noopener", tag)

    def test_home_seal_copy_is_the_approved_persian(self):
        self.assertIn(self.TITLE, self.content)
        self.assertIn(self.DESCRIPTION, self.content)
        self.assertIn(f'aria-label="{self.ARIA_LABEL}"', self.content)
        self.assertIn(f'alt="{self.ALT}"', self.content)

    def test_home_seal_lives_inside_the_trust_card(self):
        claims = self.content.index("trust-mark")
        seal = self.content.index("footer-trust")
        self.assertLess(claims, seal)
        # Still the same section: the three claims' <ul> closes before it.
        self.assertLess(self.content.index("</ul>", claims), seal)
        # No <section> may start between the claims and the seal (the seal must
        # not have spawned its own section).
        self.assertNotIn("<section", self.content[claims:seal])
        # The next approved section marker comes after the seal when present —
        # it is conditional (hidden on an empty database), so only assert it
        # when it rendered.
        newest = self.content.find('id="home-newest-title"')
        if newest != -1:
            self.assertLess(seal, newest)
        self.assertIn('id="home-hero-title"', self.content)

    def test_home_deferred_claims_still_absent(self):
        for claim in ("۲۴ ساعته", "ضمانت اصالت کالا", "ارسال سریع", "تحویل سریع"):
            with self.subTest(claim=claim):
                self.assertNotIn(claim, self.content)

    def test_home_single_h1_untouched_by_seal(self):
        self.assertEqual(self.content.count("<h1"), 1)
