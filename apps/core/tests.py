"""Phase 0 tests — core application (foundation)."""

from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import User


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