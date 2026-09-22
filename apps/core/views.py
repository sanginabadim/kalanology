"""Core application views — home page and custom error handlers."""

from django.shortcuts import render


def home(request):
    """Render the foundation home page (used to verify the base template/theme)."""
    return render(request, "home.html")


def contact(request):
    """Public contact page (static content only — no model/form/query)."""
    return render(request, "core/contact.html")


def handler404(request, exception):
    """Custom 404 page (templates/errors/404.html)."""
    return render(request, "errors/404.html", status=404)


def handler403(request, exception):
    """Custom 403 page (templates/errors/403.html)."""
    return render(request, "errors/403.html", status=403)


def handler500(request):
    """Custom 500 page (templates/errors/500.html)."""
    return render(request, "errors/500.html", status=500)