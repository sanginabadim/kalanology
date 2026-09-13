"""Phase 0 tests — core application (foundation)."""

from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse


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