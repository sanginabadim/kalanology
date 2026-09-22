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
    path(
        "products/<str:slug>/reviews/create/",
        views.product_review_create,
        name="product_review_create",
    ),
    path("reviews/<int:review_id>/delete/", views.review_delete, name="review_delete"),
    path("categories/", views.category_list, name="category_list"),
    path("categories/<str:slug>/", views.category_detail, name="category_detail"),
]