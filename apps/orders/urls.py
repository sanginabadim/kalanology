"""URL routes for the orders application.

Orders are addressed by their human-readable ``number`` — never by a primary
key — so the URLs cannot be walked to discover other people's orders.
"""

from django.urls import path

from . import views

app_name = "orders"

urlpatterns = [
    path("checkout/", views.checkout, name="checkout"),
    path("orders/", views.order_list, name="order_list"),
    path("orders/<str:number>/", views.order_detail, name="detail"),
]