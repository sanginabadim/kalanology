"""SEO metadata helpers for the public pages (Phase 13B).

Deliberately narrow: this module only *formats* metadata that the views already
own — page titles, meta descriptions, canonicals, robots directives and the
small JSON-LD documents — and hands it to ``templates/base.html`` as plain
strings and dicts. It is a formatting module, not a layer.

No business rule lives here. Effective prices and availability are passed in by
the views *after* the existing pricing / selection / cart logic has produced
them, so structured data can never disagree with what the page — or the cart —
says. Supplier data is neither read nor emitted anywhere in this module.
"""

from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import strip_tags
from django.utils.text import Truncator

#: Brand name exactly as the storefront writes it (hero brand text, trust card).
SITE_NAME = "کالانولوژی"

#: Robots contract: public pages are indexable, thin/private screens are not.
INDEX_ROBOTS = "index, follow"
NOINDEX_ROBOTS = "noindex, follow"

#: Crawl control for ``/robots.txt``. Indexing is controlled separately by the
#: ``noindex, follow`` meta tag on the same pages — the two never conflict.
DISALLOWED_PATH_PREFIXES = (
    "/admin/",
    "/cart/",
    "/checkout/",
    "/orders/",
    "/accounts/",
    "/reviews/",
)

#: Snippet sizing: search engines truncate beyond roughly these lengths anyway,
#: so the storefront shortens its own text instead of letting it be cut mid-word.
TITLE_MAX_LENGTH = 60
DESCRIPTION_MAX_LENGTH = 155
JSON_LD_DESCRIPTION_MAX_LENGTH = 300

#: Fallback image for Open Graph / schema.org when a page has none of its own.
DEFAULT_OG_IMAGE_PATH = "img/logo.jpg"

#: schema.org availability, mapped from the cart's own verdict — never guessed.
IN_STOCK = "https://schema.org/InStock"
OUT_OF_STOCK = "https://schema.org/OutOfStock"

#: Prices are stored and displayed in Toman (Phase 9-C), so an offer declares the
#: unit the customer actually sees. Nothing is converted here: the value is passed
#: through exactly as the pricing service produced it.
CURRENCY = "IRT"

# ---------------------------------------------------------------------------
# Static copy — the only sentences this phase introduces. Each one restates what
# its page already shows, and the homepage wording stays inside the approved
# claims (no delivery-time or guarantee promises).
# ---------------------------------------------------------------------------
HOME_TITLE_SUBJECT = "کالانولوژی"
HOME_DESCRIPTION = (
    "کالانولوژی؛ علمِ یک انتخاب خوب. ارسال به سراسر کشور، پشتیبانی پاسخ‌گو "
    "و خرید مطمئن."
)
PRODUCT_LIST_DESCRIPTION = (
    "فهرست محصولات کالانولوژی؛ محصولات ویژه و جدیدترین کالاها به همراه قیمت و "
    "وضعیت موجودی هر کالا."
)
CATEGORY_LIST_DESCRIPTION = (
    "دسته‌بندی‌های کالانولوژی؛ مرور دسته‌ها و زیردسته‌ها برای پیدا کردن "
    "محصول مورد نظر."
)
CONTACT_TITLE = "تماس با Kalanology"
CONTACT_DESCRIPTION = (
    "راه‌های تماس با کالانولوژی؛ شماره‌های تماس و کانال‌های تلگرام و اینستاگرام "
    "برای پرسش درباره محصولات، ثبت سفارش و وضعیت سفارش."
)


def page_title(subject=""):
    """``<title>`` for a page: the subject plus the brand.

    An over-long subject (a 200-character product title, say) is truncated —
    the brand suffix never is. A subject that already names the brand is used
    as it stands, so the homepage title stays exactly «کالانولوژی».
    """
    subject = " ".join((subject or "").split())
    if not subject:
        return SITE_NAME
    if subject == SITE_NAME:
        return SITE_NAME
    return f"{Truncator(subject).chars(TITLE_MAX_LENGTH, truncate='…')} | {SITE_NAME}"


def meta_description(*candidates, max_length=DESCRIPTION_MAX_LENGTH):
    """First usable candidate as a snippet: HTML stripped, whitespace collapsed.

    Always called with real page data first (short description, description,
    category description) and a controlled factual sentence last, so a page
    without its own text still gets an accurate — never invented — description.
    """
    for candidate in candidates:
        text = " ".join(strip_tags(candidate or "").split())
        if text:
            return Truncator(text).chars(max_length, truncate="…")
    return ""


def product_description(product):
    """Product snippet: the catalog's own copy, else a factual sentence about the page."""
    return meta_description(
        product.short_description,
        product.description,
        f"مشخصات، قیمت و وضعیت موجودی {product.title} در {SITE_NAME}.",
    )


def category_description(category):
    """Category snippet: the category's own copy, else a factual sentence about the page."""
    return meta_description(
        category.description,
        f"محصولات دسته {category.name} در {SITE_NAME}.",
    )


def absolute_static_url(request, path):
    """Absolute URL of a static file (Open Graph and schema.org require absolute)."""
    return request.build_absolute_uri(static(path))


def absolute_url(request, url_name, **kwargs):
    """Absolute URL of a named view (same reason as above)."""
    return request.build_absolute_uri(reverse(url_name, kwargs=kwargs or None))


def canonical_for(request, page_obj=None, path=None):
    """Self-referencing canonical URL.

    Query strings are dropped, so ``/products/?utm_source=x`` canonicalises to
    ``/products/``. The single deliberate exception is a real pagination page:
    ``page > 1`` — resolved by the paginator, so junk values such as ``?page=x``
    never leak in — canonicalises to itself.
    """
    url = request.build_absolute_uri(path or request.path)
    number = getattr(page_obj, "number", 1)
    if number and number > 1:
        return f"{url}?page={number}"
    return url


def breadcrumb_json_ld(items):
    """``BreadcrumbList`` mirroring the visible breadcrumb.

    ``items`` is ``[(name, url_or_None), …]`` in display order; the last entry
    carries no URL, exactly like the visible ``aria-current`` crumb.
    """
    elements = []
    for position, (name, url) in enumerate(items, start=1):
        entry = {"@type": "ListItem", "position": position, "name": name}
        if url:
            entry["item"] = url
        elements.append(entry)
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": elements,
    }


def organization_json_ld(request):
    """Organization document for the homepage — real data only (name, URL, logo)."""
    return {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": SITE_NAME,
        "url": absolute_url(request, "core:home"),
        "logo": absolute_static_url(request, DEFAULT_OG_IMAGE_PATH),
    }


def website_json_ld(request):
    """WebSite document for the homepage (the storefront is Persian)."""
    return {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": SITE_NAME,
        "url": absolute_url(request, "core:home"),
        "inLanguage": "fa-IR",
    }


def product_json_ld(request, product, line):
    """``Product`` document built from data the view already has.

    ``line`` is the cart's verdict on this product (effective price and
    availability), so the markup can never advertise something the cart would
    refuse. Nothing supplier-related is in scope here: this function only ever
    sees the catalog product and that verdict.
    """
    document = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": product.title,
        "url": request.build_absolute_uri(request.path),
    }
    description = meta_description(
        product.short_description,
        product.description,
        max_length=JSON_LD_DESCRIPTION_MAX_LENGTH,
    )
    if description:
        document["description"] = description
    image = product.display_image
    if image:
        document["image"] = request.build_absolute_uri(image.url)
    if product.brand:
        document["brand"] = {"@type": "Brand", "name": product.brand}

    offers = {
        "@type": "Offer",
        "url": document["url"],
        "priceCurrency": CURRENCY,
        "availability": IN_STOCK if line.is_available else OUT_OF_STOCK,
    }
    # ``None`` means "not priced yet" in the catalog — never rendered as 0.
    if line.unit_price is not None:
        offers["price"] = str(line.unit_price)
    document["offers"] = offers
    return document
