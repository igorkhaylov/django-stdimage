"""The top-level ``format`` key of a variation."""

import os
import warnings
from io import BytesIO

import pytest
from django.apps.registry import Apps
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage
from django.db import models
from django.db.migrations.state import ModelState
from django.test.utils import isolate_apps
from PIL import Image, features

from stdimage import JPEGField, StdImageField
from stdimage.models import (
    FORMATS,
    VARIATION_EXTENSIONS,
    StdImageFieldFile,
    get_variation_format,
    normalize_format,
)

from .images import encode, make_variation, pattern_image, render_bytes, render_file
from .models import AvifModel, FormatsModel

HAS_AVIF = features.check("avif")
needs_avif = pytest.mark.skipif(not HAS_AVIF, reason="Pillow has no AVIF support")

JPEG_SRC = encode(pattern_image((300, 200)), "JPEG", quality=90)

SOBOR_SET = {
    "small": {"width": 400, "format": "WEBP", "kwargs": {"quality": 80, "method": 6}},
    "card": {
        "width": 640,
        "format": "AVIF",
        "kwargs": {"quality": 60, "subsampling": "4:4:4"},
    },
    "medium": {"width": 1200, "format": "WEBP", "kwargs": {"quality": 80, "method": 6}},
}


def opened(data):
    image = Image.open(BytesIO(data))
    image.load()
    return image


def test_formats_table():
    assert sorted(FORMATS) == ["AVIF", "JPEG", "PNG", "WEBP"]
    assert VARIATION_EXTENSIONS == {"webp", "avif", "jpeg", "png"}


@needs_avif
def test_avif_variation_name_and_format():
    variation = make_variation({"width": 64, "format": "AVIF"}, "card")
    name, data = render_file(StdImageFieldFile, JPEG_SRC, variation)
    assert name == "src/photo.card.avif"
    image = opened(data)
    assert image.format == "AVIF"
    assert image.size == (64, 43)


@pytest.mark.parametrize("value", ["avif", "Avif", "AVIF"])
def test_format_case_insensitive(value):
    assert make_variation({"width": 64, "format": value})["format"] == "AVIF"
    assert normalize_format(value) == "AVIF"


@pytest.mark.parametrize("value", ["gif", "", 5, "web p"])
def test_unknown_format_raises(value):
    with pytest.raises(ValueError, match="Supported formats: AVIF, JPEG, PNG, WEBP"):
        StdImageField(variations={"v": {"width": 10, "format": value}})


def test_format_none_is_no_format():
    assert normalize_format(None) is None
    assert "format" not in make_variation({"width": 10, "format": None})


def test_legacy_kwargs_format_keeps_webp_name():
    variation = make_variation({"width": 64, "kwargs": {"format": "JPEG"}})
    assert "format" not in variation
    name, data = render_file(StdImageFieldFile, JPEG_SRC, variation)
    assert name == "src/photo.v.webp"
    assert opened(data).format == "JPEG"


LEGACY_VARIATIONS = {
    "jpg": {"width": 64, "kwargs": {"format": "JPEG"}},
    "png": (32, 32, False, {"format": "PNG"}),
    "plain": {"width": 16},
}


def _deprecations(caught):
    return [w for w in caught if issubclass(w.category, DeprecationWarning)]


@isolate_apps("tests")
def test_legacy_kwargs_format_warns_once_per_model_field():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")

        class LegacyFormatModel(models.Model):
            image = StdImageField(upload_to="img/", variations=LEGACY_VARIATIONS)
            other = StdImageField(upload_to="img/", variations={"x": (10, 10)})

    deprecations = _deprecations(caught)
    assert [str(w.message) for w in deprecations] == [
        'tests.LegacyFormatModel.image: kwargs["format"] is deprecated (variation'
        ' "jpg", "png"); set the top-level "format" key and re-render the'
        " variations (rendervariations --replace). File names keep their current"
        " extension until then."
    ]


@isolate_apps("tests")
def test_legacy_kwargs_format_abstract_model_warns_once():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")

        class AbstractLegacy(models.Model):
            image = StdImageField(upload_to="img/", variations=LEGACY_VARIATIONS)

            class Meta:
                abstract = True

        class ChildA(AbstractLegacy):
            pass

        class ChildB(AbstractLegacy):
            pass

    assert len(_deprecations(caught)) == 1


@isolate_apps("tests")
def test_legacy_kwargs_format_silent_for_historical_models_and_clones():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")

        class LegacyHistoryModel(models.Model):
            image = StdImageField(upload_to="img/", variations=LEGACY_VARIATIONS)

    field = LegacyHistoryModel._meta.get_field("image")
    with warnings.catch_warnings():
        # Migrations build historical models from ModelState (clone() + a model
        # class in module "__fake__"), also when the project runs with -W error.
        warnings.simplefilter("error", DeprecationWarning)
        clone = field.clone()
        StdImageField(upload_to="img/", variations=LEGACY_VARIATIONS)
        state = ModelState.from_model(LegacyHistoryModel)
        historical = state.render(Apps())
    assert historical.__module__ == "__fake__"
    assert historical._meta.get_field("image").variations == field.variations
    assert clone.variations == field.variations


@isolate_apps("tests")
def test_legacy_kwargs_format_added_later_warns():
    class LateModel(models.Model):
        image = StdImageField(upload_to="img/", variations={"x": (10, 10)})

    field = LateModel._meta.get_field("image")
    with pytest.warns(DeprecationWarning, match='variation "late"'):
        field.add_variation("late", {"width": 10, "kwargs": {"format": "PNG"}})


def test_no_warning_without_legacy_format():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        StdImageField(
            variations={
                "a": {"width": 10, "kwargs": {"quality": 70}},
                "b": {"width": 10, "format": "PNG"},
                "c": (10, 10),
            }
        )
    assert not [w for w in caught if issubclass(w.category, DeprecationWarning)]


def test_conflicting_formats_raise():
    with pytest.raises(ValueError, match="Remove kwargs"):
        StdImageField(
            variations={
                "v": {"width": 10, "format": "AVIF", "kwargs": {"format": "PNG"}}
            }
        )
    raw = {**make_variation({"width": 10}), "format": "avif"}
    raw["kwargs"] = {"format": "png"}
    with pytest.raises(ValueError, match="Remove kwargs"):
        get_variation_format(raw)
    storage = InMemoryStorage()
    storage.save("src/photo.jpg", ContentFile(JPEG_SRC))
    with pytest.raises(ValueError, match="Remove kwargs"):
        StdImageFieldFile.render_variation("src/photo.jpg", raw, True, storage)


def test_same_format_in_both_ok():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        variation = make_variation(
            {"width": 64, "format": "png", "kwargs": {"format": "PNG"}}
        )
    assert not caught
    assert variation["format"] == "PNG"
    image, save_kwargs = StdImageFieldFile.process_variation(
        variation, Image.open(BytesIO(JPEG_SRC))
    )
    assert save_kwargs == {"format": "PNG", "optimize": True}
    assert variation["kwargs"] == {"format": "PNG"}  # not mutated


def test_jpeg_format_flattens_alpha_on_white():
    src = Image.new("RGBA", (200, 100), (255, 0, 0, 255))
    src.paste((0, 0, 0, 0), (0, 0, 100, 100))
    variation = make_variation({"width": 100, "format": "JPEG"})
    name, data = render_file(StdImageFieldFile, encode(src, "PNG"), variation)
    assert name == "src/photo.v.jpeg"
    image = opened(data)
    assert image.format == "JPEG"
    assert image.mode == "RGB"
    assert image.info.get("progressive")
    assert all(abs(c - 255) <= 3 for c in image.getpixel((5, 25)))
    red = image.getpixel((95, 25))
    assert red[0] > 240 and red[1] < 20 and red[2] < 20


@pytest.mark.parametrize(
    "mode, expected",
    [("L", "L"), ("RGBA", "RGBA"), ("RGB", "RGB"), ("CMYK", "RGB"), ("LA", "LA")],
)
def test_png_format_keeps_mode(mode, expected):
    variation = make_variation({"width": 50, "format": "PNG"})
    source = pattern_image((100, 60), mode)
    src_format = "JPEG" if mode in ("CMYK", "L") else "PNG"
    image, _ = StdImageFieldFile.process_variation(
        variation, Image.open(BytesIO(encode(source, src_format)))
    )
    assert image.mode == expected
    assert (
        opened(
            render_bytes(StdImageFieldFile, encode(source, src_format), variation)
        ).mode
        == expected
    )


@pytest.mark.parametrize("fmt", sorted(FORMATS))
def test_default_kwargs_per_format(fmt):
    image = Image.open(BytesIO(JPEG_SRC))
    _, save_kwargs = StdImageFieldFile.process_variation(
        make_variation({"width": 64, "format": fmt}), image
    )
    assert save_kwargs == {"format": fmt, **FORMATS[fmt]["save_kwargs"]}

    shared = {"quality": 42, "extra": 1}
    variation = make_variation({"width": 64, "format": fmt, "kwargs": shared})
    _, save_kwargs = StdImageFieldFile.process_variation(
        variation, Image.open(BytesIO(JPEG_SRC))
    )
    assert save_kwargs == {
        "format": fmt,
        **FORMATS[fmt]["save_kwargs"],
        "quality": 42,
        "extra": 1,
    }
    assert shared == {"quality": 42, "extra": 1}


@pytest.mark.django_db
def test_set_variations_uses_extension(image_upload_file, clean_media):
    obj = FormatsModel.objects.create(image=image_upload_file)
    assert obj.image.plain.name == "img/image.plain.webp"
    assert obj.image.webp.name == "img/image.webp.webp"
    assert obj.image.avif.name == "img/image.avif.avif"
    assert obj.image.jpeg.name == "img/image.jpeg.jpeg"
    assert obj.image.png.name == "img/image.png.png"


@pytest.mark.django_db
def test_delete_variations_removes_all_extensions(image_upload_file, clean_media):
    obj = FormatsModel.objects.create(image=image_upload_file)
    storage = obj.image.storage
    names = [
        getattr(obj.image, key).name for key in ("plain", "webp", "avif", "jpeg", "png")
    ]
    for name in names:
        storage.save(name, ContentFile(b"x"))
        assert storage.exists(name)
    obj.image.delete_variations()
    assert not any(storage.exists(name) for name in names)
    assert storage.exists(obj.image.name)


@pytest.mark.django_db
def test_render_all_formats(image_upload_file, clean_media):
    obj = FormatsModel.objects.create(image=image_upload_file)
    for key, fmt in [("plain", "WEBP"), ("webp", "WEBP"), ("jpeg", "JPEG")]:
        variation = obj.image.field.variations[key]
        name = StdImageFieldFile.render_variation(
            obj.image.name, variation, True, obj.image.storage
        )
        assert name == getattr(obj.image, key).name
        with obj.image.storage.open(name) as f:
            assert Image.open(f).format == fmt


def test_jpegfield_rejects_non_jpeg_format():
    with pytest.raises(ValueError, match="always JPEG"):
        JPEGField(variations={"v": {"width": 10, "format": "PNG"}})
    field = JPEGField(variations={"v": {"width": 10, "format": "jpeg"}})
    assert field.variations["v"]["format"] == "JPEG"
    assert field.attr_class.get_variation_file_name(
        "a/b.png", field.variations["v"]
    ) == ("a/b.v.jpeg")


def test_jpegfield_rejects_sharpen():
    with pytest.raises(ValueError, match="sharpen"):
        JPEGField(variations={"v": {"width": 10, "sharpen": {"radius": 1}}})


class TestCheck:
    @staticmethod
    def errors(field):
        return [e for e in field.check() if e.id == "stdimage.E001"]

    def test_check_e001_when_codec_missing(self, monkeypatch):
        monkeypatch.setattr("PIL.features.check", lambda name: name != "avif")
        errors = self.errors(AvifModel._meta.get_field("image"))
        assert len(errors) == 1
        assert "tests.AvifModel" in errors[0].msg
        assert "image" in errors[0].msg
        assert '"card"' in errors[0].msg
        assert '"avif"' in errors[0].msg

    def test_check_every_format(self, monkeypatch):
        monkeypatch.setattr("PIL.features.check", lambda name: False)
        field = FormatsModel._meta.get_field("image")
        assert len(self.errors(field)) == 4  # "plain" has no format

    def test_check_no_error_without_explicit_format(self, monkeypatch):
        monkeypatch.setattr("PIL.features.check", lambda name: False)
        from .models import SimpleModel, ThumbnailModel

        for model in (SimpleModel, ThumbnailModel):
            assert self.errors(model._meta.get_field("image")) == []

    def test_check_no_error_when_available(self, monkeypatch):
        monkeypatch.setattr("PIL.features.check", lambda name: True)
        assert self.errors(FormatsModel._meta.get_field("image")) == []
        assert self.errors(AvifModel._meta.get_field("image")) == []


def test_sobor_set():
    field = StdImageField(upload_to="img/", variations=SOBOR_SET)
    names = {
        key: field.attr_class.get_variation_file_name("news/a.jpg", variation)
        for key, variation in field.variations.items()
    }
    assert names == {
        "small": "news/a.small.webp",
        "card": "news/a.card.avif",
        "medium": "news/a.medium.webp",
    }
    for key in ("small", "medium"):
        _, save_kwargs = StdImageFieldFile.process_variation(
            field.variations[key], Image.open(BytesIO(JPEG_SRC))
        )
        assert save_kwargs == {"format": "WEBP", "quality": 80, "method": 6}


@needs_avif
def test_sobor_set_avif_renders():
    field = StdImageField(upload_to="img/", variations=SOBOR_SET)
    src = encode(pattern_image((900, 600)), "JPEG")
    name, data = render_file(StdImageFieldFile, src, field.variations["card"])
    assert name == "src/photo.card.avif"
    assert opened(data).size == (640, 427)


@needs_avif
@pytest.mark.django_db
def test_avif_source_upload_renders(clean_media):
    from django.core.files.uploadedfile import SimpleUploadedFile

    data = encode(pattern_image((200, 100)), "AVIF")
    obj = AvifModel.objects.create(image=SimpleUploadedFile("pic.avif", data))
    assert obj.image.card.name == "img/pic.card.avif"
    assert os.path.exists(obj.image.card.path)
    assert obj.image.card.width == 64


def test_jpegfield_with_default_variations_drops_format_and_sharpen(settings):
    defaults = {
        "small": {"width": 400, "format": "WEBP", "kwargs": {"quality": 80}},
        "card": {"width": 640, "format": "AVIF", "sharpen": {"radius": 0.6}},
        "jpeg": {"width": 300, "format": "JPEG"},
        "thumb": (100, 100, True),
    }
    snapshot = {
        name: dict(v) if isinstance(v, dict) else v for name, v in defaults.items()
    }
    settings.STDIMAGE_DEFAULT_VARIATIONS = defaults
    field = JPEGField(upload_to="img/")
    assert defaults == snapshot  # the setting is not mutated
    assert set(field.variations) == {"small", "card", "jpeg", "thumb"}
    for variation in field.variations.values():
        assert "format" not in variation
        assert "sharpen" not in variation
    assert field.variations["small"]["kwargs"] == {"quality": 80}
    assert field.variations["card"]["width"] == 640
    assert field.attr_class.get_variation_file_name(
        "a/b.png", field.variations["card"]
    ) == ("a/b.card.jpeg")
    # The same settings still apply as they are to StdImageField.
    assert StdImageField(upload_to="img/").variations["card"]["format"] == "AVIF"
    # Positional arguments keep their v1.2.0 meaning.
    positional = JPEGField("Photo", "photo", {"v": (10, 10)}, False, True)
    assert set(positional.variations) == {"v"}
    assert positional.render_variations is False
    assert positional.force_min_size is True
