"""Presentation helpers for the cart app (navbar badge only).

Lives here instead of a context processor so the cart adds no global settings
and no query at all for guests.
"""

from django import template
from django.db.models import Sum

from ..models import CartItem
from ..services.session_cart import get_session_cart

register = template.Library()


@register.inclusion_tag("cart/partials/nav_link.html", takes_context=True)
def cart_link(context):
    """Render the navbar cart link together with the current item count."""
    request = context.get("request")
    count = 0
    if request is not None:
        if request.user.is_authenticated:
            count = (
                CartItem.objects.filter(cart__user=request.user).aggregate(
                    total=Sum("quantity")
                )["total"]
                or 0
            )
        else:
            count = sum(get_session_cart(request).values())
    return {"cart_item_count": count}