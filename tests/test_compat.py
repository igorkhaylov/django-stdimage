"""Backward compatibility with django-stdimage v1.2.0."""

import pytest
from django.core.management import call_command
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.state import ModelState

from stdimage.models import StdImageField
from tests.bcapp.models import BCModel

from .models import ResizeModel


class TestDeconstruct:
    def test_deconstruct_has_no_variations(self):
        field = StdImageField(upload_to="img/", variations={"thumbnail": (100, 75)})
        name, path, args, kwargs = field.deconstruct()
        assert path == "stdimage.models.StdImageField"
        assert "variations" not in kwargs
        assert kwargs["force_min_size"] is False
        assert kwargs["max_length"] == 500

        without = StdImageField(upload_to="img/").deconstruct()
        assert without[1:] == (path, args, kwargs)

        rebuilt = StdImageField(*args, **kwargs)
        assert rebuilt.deconstruct()[1:] == (path, args, kwargs)

    def test_old_migration_kwargs_accepted(self):
        field = StdImageField(
            upload_to="img/",
            variations={"thumbnail": (100, 75)},
            force_min_size=False,
            max_length=500,
        )
        assert set(field.variations) == {"thumbnail"}
        assert field.variations["thumbnail"]["width"] == 100

    def test_clone_keeps_variations(self, settings):
        field = StdImageField(
            upload_to="img/",
            variations={"card": {"width": 640}, "thumb": (100, 75, True)},
        )
        settings.STDIMAGE_DEFAULT_VARIATIONS = {"x": {"width": 10}}
        clone = field.clone()
        assert clone.variations == field.variations
        assert clone._variations is field._variations
        assert clone.deconstruct()[1:] == field.deconstruct()[1:]

    def test_clone_keeps_default_set_of_construction_time(self, settings):
        field = StdImageField(upload_to="img/")
        settings.STDIMAGE_DEFAULT_VARIATIONS = {"x": {"width": 10}}
        assert field.clone().variations == field.variations

    def test_clone_subclass_with_fixed_variations(self):
        class FixedField(StdImageField):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, variations={"thumb": (50, 50)}, **kwargs)

            def deconstruct(self):
                name, path, args, kwargs = super().deconstruct()
                kwargs.pop("variations", None)
                return name, path, args, kwargs

        field = FixedField(upload_to="img/")
        assert set(field.clone().variations) == {"thumb"}

    def test_clone_subclass_deconstruct_with_variations(self):
        class LoudField(StdImageField):
            def deconstruct(self):
                name, path, args, kwargs = super().deconstruct()
                return name, path, args, {**kwargs, "variations": self._variations}

        field = LoudField(upload_to="img/", variations={"a": (10, 10)})
        assert set(field.clone().variations) == {"a"}

    def test_model_state_keeps_variations(self):
        state = ModelState.from_model(ResizeModel)
        field = state.fields["image"]
        assert set(field.variations) == {"medium", "thumbnail"}


@pytest.mark.django_db
class TestMigrations:
    @pytest.fixture(autouse=True)
    def _bcapp_migrations(self, settings):
        settings.MIGRATION_MODULES = {"bcapp": "tests.bcapp.migrations"}
        settings.STDIMAGE_DEFAULT_VARIATIONS = {"x": {"width": 10}}

    def test_makemigrations_no_changes(self, capsys):
        # --check exits with SystemExit(1) when a migration would be written.
        call_command("makemigrations", "bcapp", "--check", "--dry-run")
        assert "No changes detected" in capsys.readouterr().out

    def test_old_migration_builds_historical_field(self):
        state = MigrationLoader(None).project_state(("bcapp", "0001_initial"))
        model = state.apps.get_model("bcapp", "BCModel")
        picture = model._meta.get_field("picture")
        assert set(picture.variations) == {"thumbnail", "full"}
        assert picture.variations["thumbnail"]["width"] == 100
        photo = model._meta.get_field("photo")
        assert set(photo.variations) == {"thumbnail", "small", "medium", "large"}
        # The current model has other variations, the schema is the same.
        assert set(BCModel._meta.get_field("picture").variations) == {"small", "card"}
