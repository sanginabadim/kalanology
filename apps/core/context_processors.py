"""Request-scoped SEO defaults (Phase 13B).

These are the values that are identical on every page: the self-referencing
canonical, the robots directive, the site name and the fallback Open Graph
image. A view overrides any of them per page simply by putting the same key in
its context — ``seo_title``, ``seo_description``, ``seo_robots``,
``seo_canonical``, ``seo_og_type``, ``seo_og_image``, ``seo_json_ld`` — so the
SEO head in ``base.html`` needs no branching logic of its own.
"""

from . import seo


def seo_defaults(request):
    return {
        # An empty title/description means "this page did not opt into the SEO
        # layer", so base.html falls back to its own title block (the private
        # and error pages keep the titles they already had).
        "seo_title": "",
        "seo_description": "",
        "seo_robots": seo.INDEX_ROBOTS,
        "seo_canonical": seo.canonical_for(request),
        "seo_og_type": "website",
        "seo_og_image": seo.absolute_static_url(request, seo.DEFAULT_OG_IMAGE_PATH),
        "seo_site_name": seo.SITE_NAME,
        "seo_json_ld": (),
    }
