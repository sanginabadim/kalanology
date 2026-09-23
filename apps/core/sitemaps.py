"""Sitemap definitions (Phase 13B).

Uses Django's bundled ``django.contrib.sitemaps`` — no new dependency. Every
queryset here mirrors the public filter the matching view already applies
(``is_active=True``), so a hidden product or category can never leak into the
sitemap, and neither can a private/transactional route.

``changefreq``/``priority`` are deliberately not set: search engines ignore them,
and inventing values would be guesswork. ``lastmod`` comes from the models' own
``updated_at`` timestamps.
"""

from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from apps.catalog.models import Category, Product


class StaticViewSitemap(Sitemap):
    """The static public pages (homepage, the two listings, contact)."""

    def items(self):
        return [
            "core:home",
            "catalog:product_list",
            "catalog:category_list",
            "core:contact",
        ]

    def location(self, item):
        return reverse(item)


class ProductSitemap(Sitemap):
    """Every active product, newest change first."""

    def items(self):
        return Product.objects.filter(is_active=True).order_by("-updated_at", "-pk")

    def lastmod(self, obj):
        return obj.updated_at

    def location(self, obj):
        return reverse("catalog:product_detail", kwargs={"slug": obj.slug})


class CategorySitemap(Sitemap):
    """Every active category — root or child; the public pages exist for both."""

    def items(self):
        return Category.objects.filter(is_active=True).order_by("sort_order", "name", "pk")

    def lastmod(self, obj):
        return obj.updated_at

    def location(self, obj):
        return reverse("catalog:category_detail", kwargs={"slug": obj.slug})


#: Django's sitemap view expects ``{section: SitemapClass}``.
SITEMAPS = {
    "static": StaticViewSitemap,
    "products": ProductSitemap,
    "categories": CategorySitemap,
}
