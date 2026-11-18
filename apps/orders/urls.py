"""URL routes for the orders application.

Orders are addressed by their human-readable ``number`` — never by a primary
key — so the URLs cannot be walked to discover other people's orders.

Payment routes use ``order_id`` (primary key) because they are internal /
admin-facing flows, not customer-shareable links.
"""

from django.urls import path

from . import views

app_name = "orders"

urlpatterns = [
    path("checkout/", views.checkout, name="checkout"),
    path("orders/", views.order_list, name="order_list"),
    path("orders/<str:number>/", views.order_detail, name="detail"),
    path("payment/start/<int:order_id>/", views.payment_start, name="payment_start"),
    path("payment/mock/<int:attempt_id>/", views.mock_payment, name="mock_payment"),
    path("payment/callback/", views.payment_callback, name="payment_callback"),
]