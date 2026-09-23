"""URL routes for the core application."""

from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.home, name="home"),
    path("contact/", views.contact, name="contact"),
    # Phase 13B — crawl control for the private/transactional routes.
    path("robots.txt", views.robots_txt, name="robots_txt"),
]