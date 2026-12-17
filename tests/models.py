import os
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.db import models
from PIL import Image

from stdimage import JPEGField, StdImageField
from stdimage.models import StdImageFieldFile
from stdimage.utils import render_variations
from stdimage.validators import MaxSizeValidator, MinSizeValidator

from .storage import CountingFileSystemStorage

upload_to = "img/"


class SimpleModel(models.Model):
    """works as ImageField"""

    image = StdImageField(upload_to=upload_to)


class AdminDeleteModel(models.Model):
    """can be deleted through admin"""

    image = StdImageField(
        upload_to=upload_to,
        variations={
            "thumbnail": (100, 75),
        },
        blank=True,
        delete_orphans=True,
    )


class AdminUpdateModel(models.Model):
    """can be updated through admin, image not optional"""

    image = StdImageField(
        upload_to=upload_to,
        variations={
            "thumbnail": (100, 75),
        },
        blank=False,
        delete_orphans=True,
    )


class ResizeModel(models.Model):
    """resizes image to maximum size to fit a 640x480 area"""

    image = StdImageField(
        upload_to=upload_to,
        variations={
            "medium": {"width": 400, "height": 400},
            "thumbnail": (100, 75),
        },
    )


class ResizeCropModel(models.Model):
    """resizes image to 640x480 cropping if necessary"""

    image = StdImageField(
        upload_to=upload_to, variations={"thumbnail": (150, 150, True)}
    )


class ThumbnailModel(models.Model):
    """creates a thumbnail resized to maximum size to fit a 100x75 area"""

    image = StdImageField(
        upload_to=upload_to,
        blank=True,
        variations={"thumbnail": (100, 75)},
        delete_orphans=True,
    )


class JPEGModel(models.Model):
    """creates a thumbnail resized to maximum size to fit a 100x75 area"""

    image = JPEGField(
        upload_to=upload_to,
        blank=True,
        variations={
            "full": (None, None),
            "thumbnail": (100, 75, True),
        },
        delete_orphans=True,
    )


class MaxSizeModel(models.Model):
    image = StdImageField(upload_to=upload_to, validators=[MaxSizeValidator(16, 16)])


class MinSizeModel(models.Model):
    image = StdImageField(
        upload_to=upload_to,
        delete_orphans=True,
        validators=[MinSizeValidator(200, 200)],
    )


class ForceMinSizeModel(models.Model):
    """creates a thumbnail resized to maximum size to fit a 100x75 area"""

    image = StdImageField(
        upload_to=upload_to, force_min_size=True, variations={"thumbnail": (600, 600)}
    )


class CustomManager(models.Manager):
    """Just like Django's default, but a different class."""

    pass


class CustomManagerModel(models.Model):
    customer_manager = CustomManager()

    class Meta:
        abstract = True


class ManualVariationsModel(CustomManagerModel):
    """delays creation of 150x150 thumbnails until it is called manually"""

    image = StdImageField(
        upload_to=upload_to,
        variations={"thumbnail": (150, 150, True)},
        render_variations=False,
    )


class MyStorageModel(CustomManagerModel):
    """delays creation of 150x150 thumbnails until it is called manually"""

    image = StdImageField(
        upload_to=upload_to,
        variations={"thumbnail": (150, 150, True)},
        storage=FileSystemStorage(),
    )


def render_job(**kwargs):
    render_variations(**kwargs)
    return False


class UtilVariationsModel(models.Model):
    """delays creation of 150x150 thumbnails until it is called manually"""

    image = StdImageField(
        upload_to=upload_to,
        variations={"thumbnail": (150, 150, True)},
        render_variations=render_job,
    )


class ThumbnailWithoutDirectoryModel(models.Model):
    """Save into a generated filename that does not contain any '/' char"""

    image = StdImageField(
        upload_to=lambda instance, filename: "custom.gif",
        variations={"thumbnail": {"width": 150, "height": 150}},
    )


def custom_render_variations(file_name, variations, storage, replace=False):
    """Resize image to 100x100."""
    for _, variation in variations.items():
        variation_name = StdImageFieldFile.get_variation_name(
            file_name, variation["name"]
        )
        if storage.exists(variation_name):
            storage.delete(variation_name)

        with storage.open(file_name) as f:
            with Image.open(f) as img:
                size = 100, 100
                img = img.resize(size)

                with BytesIO() as file_buffer:
                    img.save(file_buffer, "JPEG")
                    f = ContentFile(file_buffer.getvalue())
                    storage.save(variation_name, f)

    return False


class CustomRenderVariationsModel(models.Model):
    """Use custom render_variations."""

    image = StdImageField(
        upload_to=upload_to,
        variations={"thumbnail": (150, 150)},
        render_variations=custom_render_variations,
    )


class LegacySignatureFieldFile(StdImageFieldFile):
    """Overrides the hooks with their v1.2.0 signatures and records the calls."""

    calls = []

    @classmethod
    def get_variation_name(cls, file_name, variation_name):
        path, _ = os.path.splitext(file_name)
        path, file_name = os.path.split(path)
        return os.path.join(path, f"{file_name}.legacy.{variation_name}.webp")

    @classmethod
    def render_variation(cls, *args, **kwargs):
        cls.calls.append(("render_variation", args, kwargs))
        return super().render_variation(*args, **kwargs)

    @classmethod
    def process_variation(cls, variation, image):
        cls.calls.append(("process_variation", variation["name"]))
        return super().process_variation(variation, image)


class LegacySignatureField(StdImageField):
    attr_class = LegacySignatureFieldFile


class LegacySignatureModel(models.Model):
    """A v1.2.0-style subclass: no variation sets ``format``."""

    image = LegacySignatureField(
        upload_to=upload_to,
        variations={"thumbnail": (100, 75), "small": {"width": 50}},
    )


class AvifModel(models.Model):
    image = StdImageField(
        upload_to=upload_to,
        variations={"card": {"width": 64, "format": "AVIF"}},
    )


class FormatsModel(models.Model):
    """One variation per output format, plus one without ``format``.

    Nothing is rendered on save, so no codec is needed to use the model.
    """

    image = StdImageField(
        upload_to=upload_to,
        variations={
            "plain": {"width": 40},
            "webp": {"width": 40, "format": "webp"},
            "avif": {"width": 40, "format": "AVIF"},
            "jpeg": {"width": 40, "format": "JPEG"},
            "png": {"width": 40, "format": "PNG"},
        },
        render_variations=False,
    )


counting_storage = CountingFileSystemStorage()


class CountingStorageModel(models.Model):
    """Three variations on a storage that counts open() calls."""

    image = StdImageField(
        upload_to=upload_to,
        variations={"a": (100, 75), "b": {"width": 50}, "c": (30, 30, True)},
        storage=counting_storage,
    )


class PruneModel(models.Model):
    """Two fields that may hold the same file, for ``rendervariations --prune``."""

    image = StdImageField(
        upload_to="prune/",
        variations={"thumbnail": (100, 75), "small": {"width": 400}},
        render_variations=False,
    )
    other = StdImageField(
        upload_to="prune/",
        variations={"large": {"width": 1920}},
        render_variations=False,
        blank=True,
    )


class HideAllManager(models.Manager):
    """A default manager that hides every row, like a soft-delete manager."""

    def get_queryset(self):
        return super().get_queryset().none()


class PruneNeighbourModel(models.Model):
    """A plain ImageField whose files sit next to PruneModel's files."""

    picture = models.ImageField(upload_to="prune/", blank=True)

    objects = HideAllManager()
