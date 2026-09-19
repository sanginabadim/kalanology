"""Catalog views — public, read-only product and category pages."""

from django.core.paginator import Paginator
from django.db.models import F, Prefetch
from django.shortcuts import get_object_or_404, render

from apps.cart.services.cart import build_line

from .models import Category, Product, ProductImage

PAGE_SIZE = 12

# Newest first, with featured products on top; "-pk" keeps ordering stable.
PRODUCT_ORDERING = ["-is_featured", "-created_at", "-pk"]


def _paginate(request, queryset):
    """Return the requested page (invalid/missing page falls back to page 1)."""
    paginator = Paginator(queryset, PAGE_SIZE)
    return paginator.get_page(request.GET.get("page"))


def product_list(request):
    """List all active products."""
    products = (
        Product.objects.filter(is_active=True)
        .select_related("category")
        .order_by(*PRODUCT_ORDERING)
    )
    return render(request, "catalog/product_list.html", {"page_obj": _paginate(request, products)})


def product_detail(request, slug):
    """Show a single active product together with its active gallery images."""
    product = get_object_or_404(
        Product.objects.select_related("category").prefetch_related(
            Prefetch(
                "images",
                queryset=ProductImage.objects.filter(is_active=True).order_by(
                    "sort_order", "id"
                ),
                to_attr="active_images",
            )
        ),
        slug=slug,
        is_active=True,
    )

    # Atomic increment (no read-modify-write race). The number rendered on this
    # request may be one view behind — acceptable for this phase.
    Product.objects.filter(pk=product.pk).update(views_count=F("views_count") + 1)

    # Buyability and the effective price come from the same business rules the
    # cart uses (one extra query for the effective supplier; the price itself
    # is read off that supplier row with no further query).
    line = build_line(product, 1)

    return render(
        request, "catalog/product_detail.html", {"product": product, "line": line}
    )


def category_list(request):
    """List active root categories, each with its active children."""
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
        .order_by("sort_order", "name", "pk")
    )
    return render(request, "catalog/category_list.html", {"categories": categories})


def category_detail(request, slug):
    """Show one active category: its active children and its own active products.

    Products of sub-categories are intentionally NOT merged in (documented
    Phase 2 limitation) — visitors navigate through the child links instead.
    """
    category = get_object_or_404(Category, slug=slug, is_active=True)
    children = category.children.filter(is_active=True).order_by("sort_order", "name", "pk")
    products = (
        Product.objects.filter(is_active=True, category=category)
        .select_related("category")
        .order_by(*PRODUCT_ORDERING)
    )
    return render(
        request,
        "catalog/category_detail.html",
        {
            "category": category,
            "children": children,
            "page_obj": _paginate(request, products),
        },
    )