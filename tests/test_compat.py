"""Backward compatibility with django-stdimage v1.2.0."""

import ast
import configparser
import functools
import inspect
import json
import os
import pickle
import subprocess  # nosec B404
from io import BytesIO
from pathlib import Path

import pytest
from django.core.files.storage import InMemoryStorage
from django.core.management import call_command
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.state import ModelState
from django.db.migrations.writer import MigrationWriter
from django.db.models.fields.files import ImageFieldFile
from PIL import Image

from stdimage import JPEGField, StdImageField, utils
from stdimage.models import DEFAULT_VARIATIONS, JPEGFieldFile, StdImageFieldFile
from tests.bcapp.models import BCModel

from . import legacy_v120
from .images import (
    encode,
    jpeg_with,
    make_variation,
    pattern_image,
    render_file,
    srgb_icc,
)
from .legacy_v120 import LegacyFile, LegacyJPEGFile, legacy_render
from .models import (
    JPEGModel,
    LegacySignatureFieldFile,
    LegacySignatureModel,
    ResizeModel,
    SimpleModel,
    ThumbnailModel,
)

V120_VARIATION_KEYS = {"width", "height", "crop", "resample", "kwargs", "name"}
V120_STATE_KEYS = {"name", "closed", "_committed", "_file", "instance", "field"}

SOURCES = {
    "rgb_jpeg": lambda: encode(pattern_image((600, 400)), "JPEG", quality=90),
    "large_jpeg": lambda: encode(pattern_image((2400, 1600)), "JPEG", quality=90),
    "rgba_png": lambda: encode(pattern_image((600, 400), "RGBA"), "PNG"),
    "p_gif": lambda: encode(pattern_image((600, 400), "P"), "GIF", transparency=0),
    "l_jpeg": lambda: encode(pattern_image((600, 400), "L"), "JPEG"),
    "cmyk_jpeg": lambda: encode(pattern_image((600, 400), "CMYK"), "JPEG"),
    "srgb_icc_exif1_jpeg": lambda: jpeg_with((600, 400), orientation=1, icc=srgb_icc()),
    "tiny_jpeg": lambda: encode(pattern_image((50, 50)), "JPEG"),
}

VARIATIONS = {
    **DEFAULT_VARIATIONS,
    "t100x75": (100, 75),
    "crop150": (150, 150, True),
    "box400": {"width": 400, "height": 400},
    "q70": {"width": 300, "kwargs": {"quality": 70}},
    "full": (None, None),
}


@functools.cache
def source(key):
    return SOURCES[key]()


def with_format(params, fmt):
    if isinstance(params, (list, tuple)):
        params = dict(zip(("width", "height", "crop", "kwargs"), params))
    return {**params, "format": fmt}


def process_kwargs(file_cls, src, variation):
    with Image.open(BytesIO(src)) as img:
        return file_cls.process_variation(variation, image=img)[1]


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

    @pytest.mark.parametrize("remove", ["del", "pop"])
    def test_subclass_deconstruct_removes_variations(self, remove):
        # The Django docs pattern for an argument fixed in __init__; it worked with
        # v1.2.0 and must not raise KeyError in makemigrations/migrate.
        class AvatarField(StdImageField):
            def __init__(self, *args, **kwargs):
                kwargs["variations"] = {"thumb": (64, 64, True)}
                super().__init__(*args, **kwargs)

            def deconstruct(self):
                name, path, args, kwargs = super().deconstruct()
                if remove == "del":
                    del kwargs["variations"]
                else:
                    kwargs.pop("variations")
                return name, path, args, kwargs

        field = AvatarField(upload_to="avatars/", blank=True)
        name, path, args, kwargs = field.deconstruct()
        assert kwargs == {
            "upload_to": "avatars/",
            "blank": True,
            "max_length": 500,
            "force_min_size": False,
        }
        MigrationWriter.serialize(field)
        assert set(AvatarField(*args, **kwargs).variations) == {"thumb"}
        assert set(field.clone().variations) == {"thumb"}

    def test_subclass_deconstruct_override_keeps_v120_kwargs(self):
        class TaggedField(StdImageField):
            def __init__(self, *args, tag="x", **kwargs):
                self.tag = tag
                super().__init__(*args, **kwargs)

            def deconstruct(self):
                name, path, args, kwargs = super().deconstruct()
                return name, path, args, {**kwargs, "tag": self.tag}

        variations = {"a": (10, 10)}
        field = TaggedField(upload_to="img/", variations=variations, tag="y")
        kwargs = field.deconstruct()[3]
        assert kwargs["variations"] is variations
        assert kwargs["tag"] == "y"
        clone = field.clone()
        assert set(clone.variations) == {"a"}
        assert clone.tag == "y"

    def test_subclass_without_deconstruct_override_drops_variations(self):
        class PlainSubclass(StdImageField):
            pass

        field = PlainSubclass(upload_to="img/", variations={"a": (10, 10)})
        assert "variations" not in field.deconstruct()[3]
        assert set(field.clone().variations) == {"a"}

    def test_jpegfield_deconstruct_has_no_variations(self):
        field = JPEGField(upload_to="img/", variations={"a": (10, 10)})
        kwargs = field.deconstruct()[3]
        assert "variations" not in kwargs
        assert kwargs["force_min_size"] is False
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


class TestNamesAndShape:
    @pytest.mark.django_db
    def test_default_set_names_unchanged(self, image_upload_file, clean_media):
        obj = SimpleModel.objects.create(image=image_upload_file)
        for name in ("thumbnail", "small", "medium", "large"):
            variation = getattr(obj.image, name)
            assert variation.name == f"img/image.{name}.webp"
            assert variation.url == f"/img/image.{name}.webp"
            assert os.path.exists(variation.path)

    def test_get_variation_name_default(self):
        name = "news/2026/a.jpg"
        assert StdImageFieldFile.get_variation_name(name, "card") == (
            "news/2026/a.card.webp"
        )
        assert JPEGFieldFile.get_variation_name(name, "card") == (
            "news/2026/a.card.jpeg"
        )
        assert StdImageFieldFile.get_variation_name("a.png", "x") == "a.x.webp"

    def test_get_variation_name_signature(self):
        for cls in (StdImageFieldFile, JPEGFieldFile):
            params = inspect.signature(cls.get_variation_name).parameters
            positional = [
                p.name for p in params.values() if p.kind is p.POSITIONAL_OR_KEYWORD
            ]
            assert positional == ["file_name", "variation_name"]
            assert params["ext"].kind is inspect.Parameter.KEYWORD_ONLY

    @pytest.mark.parametrize(
        "variations",
        [
            None,
            {"a": (100, 75), "b": (150, 150, True), "c": (10, 10, False, {})},
            {"a": {"width": 400}, "b": {"width": 10, "height": 10, "crop": True}},
            {"a": {"width": 400, "format": None}},
        ],
    )
    def test_variation_dict_shape_unchanged(self, variations):
        for field_class in (StdImageField, JPEGField):
            field = field_class(upload_to="img/", variations=variations)
            for variation in field.variations.values():
                assert set(variation) == V120_VARIATION_KEYS

    def test_variation_values_unchanged(self):
        field = StdImageField(upload_to="img/", variations={"a": (100, 75)})
        assert field.variations["a"] == {
            "width": 100,
            "height": 75,
            "crop": False,
            "resample": Image.Resampling.LANCZOS,
            "kwargs": {},
            "name": "a",
        }


@pytest.mark.parametrize("src_key", sorted(SOURCES))
@pytest.mark.parametrize("var_key", sorted(VARIATIONS))
class TestByteIdentity:
    def test_default_webp_byte_identical_to_v120(self, src_key, var_key):
        src = source(src_key)
        variation = make_variation(VARIATIONS[var_key], var_key)
        name, data = render_file(StdImageFieldFile, src, variation)
        assert name == f"src/photo.{var_key}.webp"
        assert data == legacy_render(LegacyFile, src, variation)
        assert process_kwargs(StdImageFieldFile, src, variation) == process_kwargs(
            LegacyFile, src, variation
        )

    def test_explicit_webp_equals_implicit(self, src_key, var_key):
        src = source(src_key)
        implicit = make_variation(VARIATIONS[var_key], var_key)
        explicit = make_variation(with_format(VARIATIONS[var_key], "WEBP"), var_key)
        assert explicit["format"] == "WEBP"
        assert render_file(StdImageFieldFile, src, explicit) == render_file(
            StdImageFieldFile, src, implicit
        )
        assert process_kwargs(StdImageFieldFile, src, explicit) == process_kwargs(
            StdImageFieldFile, src, implicit
        )


@pytest.mark.parametrize("src_key", sorted(SOURCES))
@pytest.mark.parametrize("var_key", ["full", "thumbnail"])
def test_jpegfield_byte_identical_to_v120(src_key, var_key):
    src = source(src_key)
    params = JPEGModel._meta.get_field("image")._variations[var_key]
    variation = make_variation(params, var_key, field_class=JPEGField)
    name, data = render_file(JPEGFieldFile, src, variation)
    assert name == f"src/photo.{var_key}.jpeg"
    assert data == legacy_render(LegacyJPEGFile, src, variation)

    explicit = make_variation(
        with_format(params, "jpeg"), var_key, field_class=JPEGField
    )
    assert render_file(JPEGFieldFile, src, explicit) == (name, data)


def test_legacy_copy_is_verbatim():
    repo = Path(__file__).resolve().parent.parent
    try:
        original = subprocess.run(  # nosec B603 B607
            ["git", "show", "v1.2.0:stdimage/models.py"],
            cwd=repo,
            capture_output=True,
            check=True,
            text=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git or tag v1.2.0 is not available")

    def methods(tree, class_name):
        cls = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef) and node.name == class_name
        )
        return {
            node.name: ast.dump(node)
            for node in cls.body
            if isinstance(node, ast.FunctionDef)
        }

    old = ast.parse(original)
    copy = ast.parse(Path(legacy_v120.__file__).read_text())
    old_file, copy_file = methods(old, "StdImageFieldFile"), methods(copy, "LegacyFile")
    for name in ("is_smaller", "process_variation"):
        assert copy_file[name] == old_file[name], name
    assert (
        methods(copy, "LegacyJPEGFile")["process_variation"]
        == methods(old, "JPEGFieldFile")["process_variation"]
    )


@pytest.mark.django_db
def test_old_signature_subclass(image_upload_file, clean_media):
    calls = LegacySignatureFieldFile.calls
    calls.clear()
    obj = LegacySignatureModel.objects.create(image=image_upload_file)
    image = obj.image
    names = {
        "thumbnail": "img/image.legacy.thumbnail.webp",
        "small": "img/image.legacy.small.webp",
    }
    for key, name in names.items():
        assert getattr(image, key).name == name
        assert os.path.exists(getattr(image, key).path)

    image.render_variations(replace=True)
    utils.render_variations(
        image.name,
        image.field.variations,
        replace=True,
        storage=image.storage,
        field_class=LegacySignatureFieldFile,
    )
    renders = [call for call in calls if call[0] == "render_variation"]
    assert len(renders) == 6
    for _, args, kwargs in renders:
        assert len(args) == 4
        assert kwargs == {}
        assert args[0] == "img/image.jpg"
    assert sum(call[0] == "process_variation" for call in calls) == 6

    image.delete_variations()
    for key in names:
        assert not os.path.exists(getattr(image, key).path)


@pytest.mark.django_db
def test_pickle_v120_state(image_upload_file, clean_media):
    obj = ThumbnailModel.objects.create(image=image_upload_file)
    image = obj.image
    field = image.field

    def file_state(name):
        return {
            "name": name,
            "closed": False,
            "_committed": True,
            "_file": None,
            "instance": obj,
            "field": field,
        }

    # The state a v1.2.0 process pickled (e.g. into a Redis cache).
    state = {
        **file_state("img/image.jpg"),
        "variations": {"thumbnail": file_state("img/image.thumbnail.webp")},
    }
    restored = StdImageFieldFile.__new__(StdImageFieldFile)
    restored.__setstate__(state)
    assert restored.name == "img/image.jpg"
    assert isinstance(restored.thumbnail, ImageFieldFile)
    assert restored.thumbnail.name == "img/image.thumbnail.webp"
    assert restored.thumbnail.url == "/img/image.thumbnail.webp"

    assert set(image.__getstate__()) == V120_STATE_KEYS | {"variations"}
    assert set(image.__getstate__()["variations"]["thumbnail"]) == V120_STATE_KEYS
    roundtrip = pickle.loads(pickle.dumps(image))  # nosec B301
    assert roundtrip.thumbnail.name == image.thumbnail.name
    assert pickle.loads(pickle.dumps(obj)).image.thumbnail.name == (  # nosec B301
        "img/image.thumbnail.webp"
    )


class TestJSONRoundtrip:
    """Variations survive a JSON round trip (Celery's default serializer)."""

    @staticmethod
    def _render(variations):
        storage = InMemoryStorage()
        storage.save("src/a.jpg", BytesIO(source("rgb_jpeg")))
        utils.render_variations("src/a.jpg", variations, replace=True, storage=storage)
        names = [f"src/{n}" for n in storage.listdir("src")[1] if n != "a.jpg"]
        return {name: storage.open(name).read() for name in names}

    def test_variations_json_roundtrip(self):
        field = StdImageField(
            upload_to="img/",
            variations={
                "c": {
                    "width": 64,
                    "format": "png",
                    "sharpen": {"radius": 0.6, "percent": 60, "threshold": 2},
                    "kwargs": {"optimize": False},
                },
                "d": (32, 32, True),
            },
        )
        raw = json.loads(json.dumps(field.variations))
        rendered = self._render(field.variations)
        assert set(rendered) == {"src/a.c.png", "src/a.d.webp"}
        assert self._render(raw) == rendered

    def test_raw_lower_case_format(self):
        raw = {
            "w": {
                "name": "w",
                "width": 64,
                "height": None,
                "crop": False,
                "resample": 1,
                "kwargs": {},
                "format": "webp",
            }
        }
        expected = self._render({"w": make_variation({"width": 64}, "w")})
        assert self._render(raw) == {"src/a.w.webp": expected["src/a.w.webp"]}


def test_public_api_exports():
    from stdimage import JPEGField as exported_jpeg, StdImageField as exported_std

    assert exported_std is StdImageField
    assert exported_jpeg is JPEGField
    params = inspect.signature(utils.render_variations).parameters
    assert list(params) == [
        "file_name",
        "variations",
        "replace",
        "storage",
        "field_class",
    ]
    assert params["replace"].default is False
    assert params["field_class"].default is StdImageFieldFile


@pytest.mark.django_db
def test_serializer_keys_unchanged(image_upload_file, clean_media):
    pytest.importorskip("rest_framework")
    from stdimage.serializers import StdImageSerializer

    obj = SimpleModel.objects.create(image=image_upload_file)
    data = StdImageSerializer().to_representation(obj.image)
    assert set(data) == {"original", "thumbnail", "small", "medium", "large"}
    assert data["small"] == "/img/image.small.webp"


def test_package_version_above_v120():
    # v1.2.0 installs as 6.1.0: pip only replaces it with a greater version.
    config = configparser.ConfigParser()
    config.read(Path(__file__).resolve().parent.parent / "setup.cfg")
    version = tuple(int(part) for part in config["metadata"]["version"].split("."))
    assert version > (6, 1, 0)
