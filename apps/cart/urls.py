"""URL routes for the cart application.

``<str:…>``-free on purpose: a cart row is identified by ``product_id`` in the
POST body, never by a database id in the URL.
"""

from django.urls import path

from . import views

app_name = "cart"

urlpatterns = [
    path("", views.cart_detail, name="detail"),
    path("add/", views.cart_add, name="add"),
    path("update/", views.cart_update, name="update"),
    path("remove/", views.cart_remove, name="remove"),
    path("clear/", views.cart_clear, name="clear"),
]