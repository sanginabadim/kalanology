"""Core application views — home page and custom error handlers."""

from django.db.models import Prefetch
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse

from apps.catalog.models import Category, Product
from apps.catalog.views import _card_prefetches, _cards

from . import seo

# Homepage caps: one row of featured products, one row of newest products and
# one row of root categories — the same card/section shape as the catalog.
HOME_PRODUCT_LIMIT = 8
HOME_CATEGORY_LIMIT = 8

# Newest first; "-pk" keeps the order stable when two rows share a timestamp.
HOME_PRODUCT_ORDERING = ("-created_at", "-pk")


def home(request):
    """Public homepage: hero, trust card, featured, newest and categories.

    All product rows go through the catalog's shared card construction
    (``_card_prefetches`` / ``_cards``), so the rendered price and
    availability always come from the same selection + cart logic the rest of
    the site uses — nothing pricing- or supplier-related is re-implemented
    here, and no supplier internals reach the template.
    """
    featured_products = (
        Product.objects.filter(is_active=True, is_featured=True)
        .select_related("category")
        .prefetch_related(*_card_prefetches())
        .order_by(*HOME_PRODUCT_ORDERING)[:HOME_PRODUCT_LIMIT]
    )
    # Newest deliberately excludes featured rows so the two sections never
    # show the same product twice.
    newest_products = (
        Product.objects.filter(is_active=True, is_featured=False)
        .select_related("category")
        .prefetch_related(*_card_prefetches())
        .order_by(*HOME_PRODUCT_ORDERING)[:HOME_PRODUCT_LIMIT]
    )
    categories = (
        Category.objects.filter(is_active=True, parent__isnull=True)
        .prefetch_related(
            Prefetch(
                "children",
                queryset=Category.objects.filter(is_active=True).order_by(
                    "sort_order", "name", "pk"
                ),
            )
        )
        .order_by("sort_order", "name", "pk")[:HOME_CATEGORY_LIMIT]
    )

    return render(
        request,
        "home.html",
        {
            "featured_cards": _cards(featured_products),
            "newest_cards": _cards(newest_products),
            "categories": categories,
            "seo_title": seo.page_title(seo.HOME_TITLE_SUBJECT),
            "seo_description": seo.HOME_DESCRIPTION,
            # Organization + WebSite describe the storefront itself, so they
            # belong on the homepage only.
            "seo_json_ld": [
                seo.organization_json_ld(request),
                seo.website_json_ld(request),
            ],
        },
    )


def contact(request):
    """Public contact page (static content only — no model/form/query)."""
    return render(
        request,
        "core/contact.html",
        {
            # The contact title already names the brand, so it is left as it was.
            "seo_title": seo.CONTACT_TITLE,
            "seo_description": seo.CONTACT_DESCRIPTION,
        },
    )


def robots_txt(request):
    """``/robots.txt`` — keep crawlers away from private/transactional routes.

    This is crawl control only: indexing is decided by the ``noindex, follow``
    meta tag those pages render, so the two directives never fight each other.
    """
    sitemap_url = request.build_absolute_uri(reverse("sitemap"))
    lines = ["User-agent: *", "Allow: /"]
    lines += [f"Disallow: {path}" for path in seo.DISALLOWED_PATH_PREFIXES]
    lines += ["", f"Sitemap: {sitemap_url}"]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")


def handler404(request, exception):
    """Custom 404 page (templates/errors/404.html)."""
    return render(request, "errors/404.html", status=404)


def handler403(request, exception):
    """Custom 403 page (templates/errors/403.html)."""
    return render(request, "errors/403.html", status=403)


def handler500(request):
    """Custom 500 page (templates/errors/500.html)."""
    return render(request, "errors/500.html", status=500)