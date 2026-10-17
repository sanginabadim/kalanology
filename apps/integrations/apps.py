from django.apps import AppConfig


class IntegrationsConfig(AppConfig):
    """External data sources (Shopisho, …) writing into the generic core.

    Phase 1 ships the offline parser and its dry-run command only: no models,
    no migrations, no network client and no database writes — exactly what
    ``apps/suppliers/models.py`` docstring promises ("a separate integrations
    app").
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.integrations"
    label = "integrations"