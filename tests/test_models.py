import io
import os
import time
from copy import deepcopy

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.fields.files import ImageFieldFile
from PIL import Image

from stdimage.models import StdImageField, StdImageFieldFile

from . import models
from .models import (
    AdminDeleteModel,
    AdminUpdateModel,
    CustomRenderVariationsModel,
    ResizeCropModel,
    ResizeModel,
    SimpleModel,
    ThumbnailModel,
    ThumbnailWithoutDirectoryModel,
    UtilVariationsModel,
)

IMG_DIR = os.path.join(settings.MEDIA_ROOT, "img")

FIXTURES = [
    ("100.gif", "GIF", 100, 100),
    ("600x400.gif", "GIF", 600, 400),
    ("600x400.jpg", "JPEG", 600, 400),
    ("600x400.jpg", "PNG", 600, 400),
]


class TestStdImage:
    fixtures = {}

    @pytest.fixture(autouse=True)
    def setup(self):
        for fixture_filename, img_format, width, height in FIXTURES:
            with io.BytesIO() as f:
                img = Image.new("RGB", (width, height), (255, 55, 255))
                img.save(f, format=img_format)
                suf = SimpleUploadedFile(fixture_filename, f.getvalue())
                self.fixtures[fixture_filename] = suf

        yield

        for root, dirs, files in os.walk(settings.MEDIA_ROOT, topdown=False):
            for name in files:
                os.remove(os.path.join(root, name))
            for name in dirs:
                os.rmdir(os.path.join(root, name))


class TestModel(TestStdImage):
    """Tests StdImage ModelField"""

    def test_simple(self, db):
        """Tests if Field behaves just like Django's ImageField."""
        instance = SimpleModel.objects.create(image=self.fixtures["100.gif"])
        target_file = os.path.join(IMG_DIR, "100.gif")
        source_file = self.fixtures["100.gif"]

        assert SimpleModel.objects.count() == 1
        assert SimpleModel.objects.get(pk=1) == instance

        assert os.path.exists(target_file)

        with open(target_file, "rb") as f:
            source_file.seek(0)
            assert source_file.read() == f.read()

    def test_variations(self, db):
        """Adds image and checks filesystem as well as width and height."""
        instance = ResizeModel.objects.create(image=self.fixtures["600x400.jpg"])

        source_file = self.fixtures["600x400.jpg"]

        assert os.path.exists(os.path.join(IMG_DIR, "600x400.jpg"))
        assert instance.image.width == 600
        assert instance.image.height == 400
        path = os.path.join(IMG_DIR, "600x400.jpg")

        with open(path, "rb") as f:
            source_file.seek(0)
            assert source_file.read() == f.read()

        path = os.path.join(IMG_DIR, "600x400.medium.webp")
        assert os.path.exists(path)
        assert instance.image.medium.width == 400
        assert instance.image.medium.height <= 400
        with open(os.path.join(IMG_DIR, "600x400.medium.webp"), "rb") as f:
            source_file.seek(0)
            assert source_file.read() != f.read()

        assert os.path.exists(os.path.join(IMG_DIR, "600x400.thumbnail.webp"))
        assert instance.image.thumbnail.width == 100
        assert instance.image.thumbnail.height <= 75
        with open(os.path.join(IMG_DIR, "600x400.thumbnail.webp"), "rb") as f:
            source_file.seek(0)
            assert source_file.read() != f.read()

    def test_cropping(self, db):
        instance = ResizeCropModel.objects.create(image=self.fixtures["600x400.jpg"])
        assert instance.image.thumbnail.width == 150
        assert instance.image.thumbnail.height == 150

    def test_variations_override(self, db):
        source_file = self.fixtures["600x400.jpg"]
        target_file = "img/image.thumbnail.webp"
        os.mkdir(IMG_DIR)
        default_storage.save(target_file, source_file)
        ResizeModel.objects.create(image=self.fixtures["600x400.jpg"])
        thumbnail_path = os.path.join(IMG_DIR, "image.thumbnail.webp")
        assert os.path.exists(thumbnail_path)
        thumbnail_path = os.path.join(IMG_DIR, "image.thumbnail_1.webp")
        assert not os.path.exists(thumbnail_path)

    def test_delete_thumbnail(self, db):
        """Delete an image with thumbnail"""
        obj = ThumbnailModel.objects.create(image=self.fixtures["100.gif"])
        obj.image.delete()
        path = os.path.join(IMG_DIR, "image.gif")
        assert not os.path.exists(path)

        path = os.path.join(IMG_DIR, "image.thumbnail.gif")
        assert not os.path.exists(path)

    def test_fore_min_size(self, admin_client):
        admin_client.post(
            "/admin/tests/forceminsizemodel/add/",
            {
                "image": self.fixtures["100.gif"],
            },
        )
        path = os.path.join(IMG_DIR, "image.gif")
        assert not os.path.exists(path)

    def test_thumbnail_save_without_directory(self, db):
        obj = ThumbnailWithoutDirectoryModel.objects.create(
            image=self.fixtures["100.gif"]
        )
        obj.save()
        # Our model saves the images directly into the MEDIA_ROOT directory
        # not IMG_DIR, under a custom name
        original = os.path.join(settings.MEDIA_ROOT, "custom.gif")
        thumbnail = os.path.join(settings.MEDIA_ROOT, "custom.thumbnail.webp")
        assert os.path.exists(original)
        assert os.path.exists(thumbnail)

    def test_custom_render_variations(self, db):
        instance = CustomRenderVariationsModel.objects.create(
            image=self.fixtures["600x400.jpg"]
        )
        # Image size must be 100x100 despite variations settings
        assert instance.image.thumbnail.width == 100
        assert instance.image.thumbnail.height == 100

    def test_defer(self, db, django_assert_num_queries):
        """
        `set_variations` does not access a deferred field.

        Accessing a deferred field would cause Django to do
        a second implicit database query.
        """
        instance = ResizeModel.objects.create(image=self.fixtures["100.gif"])
        with django_assert_num_queries(1):
            deferred = ResizeModel.objects.only("pk").get(pk=instance.pk)
        with django_assert_num_queries(1):
            deferred.image
        assert instance.image.thumbnail == deferred.image.thumbnail

    @pytest.mark.django_db
    def test_variations_deepcopy_unsaved(self):
        instance_original = ResizeModel(image=self.fixtures["600x400.jpg"])
        instance = deepcopy(instance_original)
        assert isinstance(instance.image, StdImageFieldFile)
        assert instance.image == instance_original.image

    @pytest.mark.django_db
    def test_variations_deepcopy_without_image(self):
        instance_original = ThumbnailModel.objects.create(image=None)
        instance = deepcopy(instance_original)
        assert isinstance(instance.image, StdImageFieldFile)
        assert instance.image == instance_original.image

    @pytest.mark.django_db
    def test_variations_deepcopy(self):
        """Tests test_variations() with a deep copied object"""
        instance_original = ResizeModel.objects.create(
            image=self.fixtures["600x400.jpg"]
        )
        instance = deepcopy(instance_original)
        assert isinstance(instance.image, StdImageFieldFile)

        assert hasattr(instance.image, "thumbnail")
        assert hasattr(instance.image, "medium")

        assert isinstance(instance.image.thumbnail, ImageFieldFile)
        assert isinstance(instance.image.medium, ImageFieldFile)

        source_file = self.fixtures["600x400.jpg"]

        assert os.path.exists(os.path.join(IMG_DIR, "600x400.jpg"))
        assert instance.image.width == 600
        assert instance.image.height == 400
        path = os.path.join(IMG_DIR, "600x400.jpg")

        with open(path, "rb") as f:
            source_file.seek(0)
            assert source_file.read() == f.read()

        path = os.path.join(IMG_DIR, "600x400.medium.webp")
        assert os.path.exists(path)
        assert instance.image.medium.width == 400
        assert instance.image.medium.height <= 400
        with open(os.path.join(IMG_DIR, "600x400.medium.webp"), "rb") as f:
            source_file.seek(0)
            assert source_file.read() != f.read()

        assert os.path.exists(os.path.join(IMG_DIR, "600x400.thumbnail.webp"))
        assert instance.image.thumbnail.width == 100
        assert instance.image.thumbnail.height <= 75
        with open(os.path.join(IMG_DIR, "600x400.thumbnail.webp"), "rb") as f:
            source_file.seek(0)
            assert source_file.read() != f.read()

    @pytest.mark.django_db
    def test_delete_empty_field_with_delete_orphans(self, monkeypatch):
        """An empty field with delete_orphans=True can be deleted (post_delete)."""
        instance = ThumbnailModel.objects.create(image=None)
        storage = instance.image.storage
        calls = []
        monkeypatch.setattr(storage, "delete", lambda name: calls.append(name))
        instance.image.delete_variations()
        instance.delete()
        assert calls == []
        assert not ThumbnailModel.objects.exists()


class TestUtils(TestStdImage):
    """Tests Utils"""

    def test_deletion_singnal_receiver(self, db):
        obj = AdminDeleteModel.objects.create(image=self.fixtures["100.gif"])
        path = obj.image.path
        obj.delete()
        assert not os.path.exists(path)

    def test_deletion_singnal_receiver_many(self, db):
        obj = AdminDeleteModel.objects.create(image=self.fixtures["100.gif"])
        path = obj.image.path
        AdminDeleteModel.objects.all().delete()
        assert not os.path.exists(path)

    def test_pre_save_delete_callback_clear(self, admin_client):
        obj = AdminDeleteModel.objects.create(image=self.fixtures["100.gif"])
        path = obj.image.path
        admin_client.post(
            "/admin/tests/admindeletemodel/1/change/",
            {
                "image-clear": "checked",
            },
        )
        assert not os.path.exists(path)

    def test_pre_save_delete_callback_new(self, admin_client):
        obj = AdminDeleteModel.objects.create(image=self.fixtures["100.gif"])
        path = obj.image.path
        assert os.path.exists(path)
        admin_client.post(
            "/admin/tests/admindeletemodel/1/change/",
            {
                "image": self.fixtures["600x400.jpg"],
            },
        )
        assert not os.path.exists(path)
        assert os.path.exists(os.path.join(IMG_DIR, "600x400.jpg"))

    def test_pre_save_delete_callback_update(self, admin_client):
        obj = AdminUpdateModel.objects.create(image=self.fixtures["100.gif"])
        path = obj.image.path
        assert os.path.exists(path)
        admin_client.post(
            "/admin/tests/adminupdatemodel/1/change/",
            {
                "image": self.fixtures["600x400.jpg"],
            },
        )
        assert not os.path.exists(path)
        assert os.path.exists(os.path.join(IMG_DIR, "600x400.jpg"))

    def test_render_variations_callback(self, db):
        obj = UtilVariationsModel.objects.create(image=self.fixtures["100.gif"])
        file_path = obj.image.thumbnail.path
        assert os.path.exists(file_path)

    def test_render_variations_overwrite(self, db, image_upload_file):
        obj = ThumbnailModel.objects.create(image=image_upload_file)
        file_path = obj.image.thumbnail.path
        before = os.path.getmtime(file_path)
        time.sleep(0.1)
        os.remove(obj.image.path)
        assert os.path.exists(file_path)
        obj.image = image_upload_file
        obj.save()
        assert file_path == obj.image.thumbnail.path
        after = os.path.getmtime(file_path)
        assert before != after, obj.image.path


class TestValidators(TestStdImage):
    def test_max_size_validator(self, admin_client):
        response = admin_client.post(
            "/admin/tests/maxsizemodel/add/",
            {
                "image": self.fixtures["600x400.jpg"],
            },
        )
        assert "too large" in response.context["adminform"].form.errors["image"][0]
        assert not os.path.exists(os.path.join(IMG_DIR, "800x600.jpg"))

    def test_min_size_validator(self, admin_client):
        response = admin_client.post(
            "/admin/tests/minsizemodel/add/",
            {
                "image": self.fixtures["100.gif"],
            },
        )
        assert "too small" in response.context["adminform"].form.errors["image"][0]
        assert not os.path.exists(os.path.join(IMG_DIR, "100.gif"))


class TestForceMinSize:
    @staticmethod
    def _upload(width, height):
        with io.BytesIO() as f:
            Image.new("RGB", (width, height)).save(f, format="PNG")
            return SimpleUploadedFile("image.png", f.getvalue())

    def test_force_min_size_builtin_set(self):
        field = StdImageField(upload_to="img/", force_min_size=True)
        assert field.min_size == (1920, 100)

    def test_force_min_size_width_only(self):
        field = StdImageField(
            upload_to="img/", force_min_size=True, variations={"w": {"width": 300}}
        )
        assert field.min_size == (300, 0)
        field.validate(self._upload(300, 10), None)
        with pytest.raises(ValidationError):
            field.validate(self._upload(299, 10), None)

    def test_force_min_size_both_axes(self):
        field = StdImageField(
            upload_to="img/",
            force_min_size=True,
            variations={"a": (600, 100), "b": (200, 400)},
        )
        assert field.min_size == (600, 400)


class TestJPEGField(TestStdImage):
    def test_convert(self, db):
        obj = models.JPEGModel.objects.create(image=self.fixtures["100.gif"])
        assert obj.image.thumbnail.path.endswith("img/100.thumbnail.jpeg")
        assert obj.image.full.width == 100
        assert obj.image.full.height == 100

    def test_convert_multiple(self, db):
        large = models.JPEGModel.objects.create(image=self.fixtures["600x400.gif"])
        small = models.JPEGModel.objects.create(image=self.fixtures["100.gif"])

        assert large.image.field._variations["full"] == (None, None)
        assert small.image.field._variations["full"] == (None, None)

        assert large.image.full.width == 600
        assert small.image.full.width == 100


class TestDefaultVariationsSetting:
    """``variations`` omitted on a field: settings.STDIMAGE_DEFAULT_VARIATIONS wins over
    the built-in DEFAULT_VARIATIONS, and only when the setting is not defined do the
    built-in defaults apply."""

    def test_builtin_defaults_when_setting_is_absent(self, settings):
        assert not hasattr(settings, "STDIMAGE_DEFAULT_VARIATIONS")
        field = StdImageField(upload_to="img/")
        assert set(field.variations) == {"thumbnail", "small", "medium", "large"}
        assert field.variations["thumbnail"]["crop"] is True

    def test_setting_replaces_builtin_defaults(self, settings):
        settings.STDIMAGE_DEFAULT_VARIATIONS = {
            "preview": {"width": 50, "height": 50, "crop": True},
            "wide": (1200, None),
        }
        field = StdImageField(upload_to="img/")
        assert set(field.variations) == {"preview", "wide"}
        assert field.variations["preview"]["crop"] is True
        assert field.variations["wide"]["width"] == 1200

    def test_empty_setting_means_no_default_variations(self, settings):
        settings.STDIMAGE_DEFAULT_VARIATIONS = {}
        field = StdImageField(upload_to="img/")
        assert field.variations == {}

    def test_none_setting_falls_back_to_builtin_defaults(self, settings):
        settings.STDIMAGE_DEFAULT_VARIATIONS = None
        field = StdImageField(upload_to="img/")
        assert set(field.variations) == {"thumbnail", "small", "medium", "large"}

    def test_explicit_variations_win_over_the_setting(self, settings):
        settings.STDIMAGE_DEFAULT_VARIATIONS = {"preview": {"width": 50, "height": 50}}
        field = StdImageField(upload_to="img/", variations={"thumbnail": (100, 75)})
        assert set(field.variations) == {"thumbnail"}

    def test_invalid_setting_raises(self, settings):
        from django.core.exceptions import ImproperlyConfigured

        settings.STDIMAGE_DEFAULT_VARIATIONS = ["thumbnail"]
        with pytest.raises(ImproperlyConfigured):
            StdImageField(upload_to="img/")
