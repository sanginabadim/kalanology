"""Catalog views — public pages, plus the authenticated review mutations."""

from typing import NamedTuple

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import F, Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.cart.services.cart import CartLine, build_line
from apps.core import seo
from apps.orders.models import OrderItem
from apps.suppliers.services.selection import selectable_supplier_products_queryset

from .forms import ReviewForm
from .models import Category, Product, ProductImage, ProductReview

PAGE_SIZE = 12

# Newest first, with featured products on top; "-pk" keeps ordering stable.
PRODUCT_ORDERING = ["-is_featured", "-created_at", "-pk"]

# Reviews shown on the product page (pagination is a documented future item).
REVIEW_DISPLAY_LIMIT = 10

# Order statuses that prove a real purchase for the verified badge. Kept as
# plain strings to avoid importing anything from the orders domain — these are
# exactly the persisted values of Order.Status.
VERIFIED_PURCHASE_STATUSES = ["paid", "processing", "shipped", "delivered"]


class ProductCard(NamedTuple):
    """One listing card: the product plus the cart's own view of it.

    ``line`` comes from ``apps.cart.services.cart.build_line``, so a card can
    never advertise a price or a "can buy" state the cart itself would refuse.
    No pricing or supplier rule is re-implemented here.
    """

    product: Product
    line: CartLine


def _paginate(request, queryset):
    """Return the requested page (invalid/missing page falls back to page 1)."""
    paginator = Paginator(queryset, PAGE_SIZE)
    return paginator.get_page(request.GET.get("page"))


def _card_prefetches():
    """The prefetches every listing page shares.

    Both cost exactly one query per page (never one per row): the images keep
    ``Product.display_image`` query-free, and the supply rows are ordered by the
    selection service itself, so the first element is the effective supplier.
    """
    return (
        Prefetch(
            "images",
            queryset=ProductImage.objects.filter(is_active=True).order_by(
                "sort_order", "id"
            ),
            to_attr="active_images",
        ),
        Prefetch(
            "supplier_products",
            queryset=selectable_supplier_products_queryset(),
            to_attr="card_candidates",
        ),
    )


def _cards(products):
    """Build one :class:`ProductCard` per product, without extra queries."""
    cards = []
    for product in products:
        candidates = getattr(product, "card_candidates", ())
        supplier_product = candidates[0] if candidates else None
        cards.append(
            ProductCard(
                product,
                # The supplier was already resolved above, so build_line only
                # calculates the price from that row — same rules as the cart.
                build_line(product, 1, supplier_product=supplier_product),
            )
        )
    return cards


def _product_og_image(request, product):
    """Absolute product image for Open Graph, or the brand logo when there is none."""
    image = product.display_image
    if image:
        return request.build_absolute_uri(image.url)
    return seo.absolute_static_url(request, seo.DEFAULT_OG_IMAGE_PATH)


def _product_breadcrumb(request, product):
    """The trail the template renders: home → products → (category) → product."""
    items = [
        ("خانه", seo.absolute_url(request, "core:home")),
        ("محصولات", seo.absolute_url(request, "catalog:product_list")),
    ]
    if product.category:
        items.append(
            (
                product.category.name,
                seo.absolute_url(
                    request, "catalog:category_detail", slug=product.category.slug
                ),
            )
        )
    items.append((product.title, None))
    return items


def _category_breadcrumb(request, category):
    """The trail the template renders: home → categories → (parent) → category."""
    items = [
        ("خانه", seo.absolute_url(request, "core:home")),
        ("دسته‌بندی‌ها", seo.absolute_url(request, "catalog:category_list")),
    ]
    if category.parent:
        items.append(
            (
                category.parent.name,
                seo.absolute_url(
                    request, "catalog:category_detail", slug=category.parent.slug
                ),
            )
        )
    items.append((category.name, None))
    return items


def product_list(request):
    """List all active products."""
    products = (
        Product.objects.filter(is_active=True)
        .select_related("category")
        .prefetch_related(*_card_prefetches())
        .order_by(*PRODUCT_ORDERING)
    )
    page_obj = _paginate(request, products)
    return render(
        request,
        "catalog/product_list.html",
        {
            "page_obj": page_obj,
            "cards": _cards(page_obj.object_list),
            "seo_title": seo.page_title("محصولات"),
            "seo_description": seo.PRODUCT_LIST_DESCRIPTION,
            # Page 2 canonicalises to page 2; everything else canonicalises to
            # the bare path — query strings never reach the canonical.
            "seo_canonical": seo.canonical_for(request, page_obj),
            "seo_json_ld": [
                seo.breadcrumb_json_ld(
                    [("خانه", seo.absolute_url(request, "core:home")), ("محصولات", None)]
                )
            ],
        },
    )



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

    # Latest reviews, authors joined (no N+1). Anonymous visitors see the list.
    reviews = (
        ProductReview.objects.filter(product=product)
        .select_related("user")[:REVIEW_DISPLAY_LIMIT]
    )
    # Only authenticated users get the "own review / form" logic — exactly one
    # of the two is truthy for a logged-in user thanks to the unique constraint.
    user_review = None
    if request.user.is_authenticated:
        user_review = ProductReview.objects.filter(
            product=product, user=request.user
        ).first()

    return render(
        request,
        "catalog/product_detail.html",
        {
            "product": product,
            "line": line,
            "reviews": reviews,
            "user_review": user_review,
            "review_form": ReviewForm(),
            "seo_title": seo.page_title(product.title),
            "seo_description": seo.product_description(product),
            "seo_og_type": "product",
            "seo_og_image": _product_og_image(request, product),
            # The structured data reuses the very same ``line`` the page renders,
            # so price and availability can never disagree with the cart.
            "seo_json_ld": [
                seo.product_json_ld(request, product, line),
                seo.breadcrumb_json_ld(_product_breadcrumb(request, product)),
            ],
        },
    )


@login_required
@require_POST
def product_review_create(request, slug):
    """Create the user's single review for a product (POST-only, PRG).

    ``user`` and ``product`` are set server-side only; the verified-purchase
    badge is computed exactly once — here, at creation — with one ``exists()``
    query, and is never recomputed while pages render.
    """
    product = get_object_or_404(Product, slug=slug, is_active=True)
    form = ReviewForm(request.POST)
    if not form.is_valid():
        messages.error(request, form.errors.as_text())
        return redirect("catalog:product_detail", slug=product.slug)

    # IntegrityError-safe duplicate handling: the unique constraint remains the
    # source of truth, so a race or a double submit ends as one clean message.
    already = ProductReview.objects.filter(
        product=product, user=request.user
    ).exists()
    if already:
        messages.error(request, "شما قبلاً برای این محصول نظر ثبت کرده‌اید.")
        return redirect("catalog:product_detail", slug=product.slug)

    verified = OrderItem.objects.filter(
        order__user=request.user,
        order__status__in=VERIFIED_PURCHASE_STATUSES,
        product=product,
    ).exists()
    try:
        ProductReview.objects.create(
            user=request.user,
            product=product,
            body=form.cleaned_data["body"],
            is_verified_purchase=verified,
        )
    except IntegrityError:
        messages.error(request, "شما قبلاً برای این محصول نظر ثبت کرده‌اید.")
        return redirect("catalog:product_detail", slug=product.slug)

    messages.success(request, "نظر شما با موفقیت ثبت شد. سپاس از همراهی شما.")
    return redirect("catalog:product_detail", slug=product.slug)


@login_required
@require_POST
def review_delete(request, review_id):
    """Delete the user's own review (POST-only; ownership enforced in SQL).

    Filtering by ``user=request.user`` inside the queryset means another
    user's review is indistinguishable from a missing one: both yield 404, so
    enumeration/IDOR leaks nothing. Deletion is a hard delete.
    """
    review = get_object_or_404(
        ProductReview.objects.filter(pk=review_id, user=request.user)
    )
    product_slug = review.product.slug
    review.delete()
    messages.success(request, "نظر شما حذف شد.")
    return redirect("catalog:product_detail", slug=product_slug)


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
    return render(
        request,
        "catalog/category_list.html",
        {
            "categories": categories,
            "seo_title": seo.page_title("دسته‌بندی‌ها"),
            "seo_description": seo.CATEGORY_LIST_DESCRIPTION,
            "seo_json_ld": [
                seo.breadcrumb_json_ld(
                    [
                        ("خانه", seo.absolute_url(request, "core:home")),
                        ("دسته‌بندی‌ها", None),
                    ]
                )
            ],
        },
    )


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
        .prefetch_related(*_card_prefetches())
        .order_by(*PRODUCT_ORDERING)
    )
    page_obj = _paginate(request, products)
    return render(
        request,
        "catalog/category_detail.html",
        {
            "category": category,
            "children": children,
            "page_obj": page_obj,
            "cards": _cards(page_obj.object_list),
            "seo_title": seo.page_title(category.name),
            "seo_description": seo.category_description(category),
            "seo_canonical": seo.canonical_for(request, page_obj),
            "seo_json_ld": [
                seo.breadcrumb_json_ld(_category_breadcrumb(request, category))
            ],
        },
    )
