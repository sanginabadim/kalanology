"""URL routes for the catalog application.

``<str:slug>`` is used instead of ``<slug:slug>`` on purpose: Django's built-in
slug converter only matches ASCII (``[-a-zA-Z0-9_]+``), while our slugs keep
Persian characters.
"""

from django.urls import path

from . import views

app_name = "catalog"

urlpatterns = [
    path("products/", views.product_list, name="product_list"),
    path("products/<str:slug>/", views.product_detail, name="product_detail"),
    path("categories/", views.category_list, name="category_list"),
    path("categories/<str:slug>/", views.category_detail, name="category_detail"),
]