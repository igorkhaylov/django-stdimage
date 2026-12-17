from django.apps import AppConfig


class BCAppConfig(AppConfig):
    """App whose migration was written by v1.2.0 (``variations=`` in kwargs)."""

    name = "tests.bcapp"
    label = "bcapp"
    default_auto_field = "django.db.models.AutoField"
