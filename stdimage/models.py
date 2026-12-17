import logging
import os
from io import BytesIO

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db.models import signals
from django.db.models.fields.files import (
    ImageField,
    ImageFieldFile,
    ImageFileDescriptor,
)
from PIL import Image, ImageFile, ImageOps
from PIL.Image import Resampling

from .validators import MinSizeValidator

logger = logging.getLogger(__name__)

ImageFile.LOAD_TRUNCATED_IMAGES = True

# Built-in default variations, used by fields declared without ``variations=`` when
# the project does not define ``STDIMAGE_DEFAULT_VARIATIONS`` in its settings.
# Covers the most common use cases for web projects:
#   thumbnail — cropped square for avatars and grid previews
#   small     — proportional resize for cards and listings
#   medium    — proportional resize for article/content columns
#   large     — proportional resize for hero and full-width banners
DEFAULT_VARIATIONS = {
    "thumbnail": {"width": 100, "height": 100, "crop": True},
    "small": {"width": 400, "height": None},
    "medium": {"width": 800, "height": None},
    "large": {"width": 1920, "height": None},
}

# Name of the Django setting that overrides DEFAULT_VARIATIONS project-wide.
DEFAULT_VARIATIONS_SETTING = "STDIMAGE_DEFAULT_VARIATIONS"


def get_default_variations():
    """Return the variations for fields declared without ``variations=``.

    ``settings.STDIMAGE_DEFAULT_VARIATIONS`` wins when it is defined: a dict of the
    same shape as the ``variations`` argument (``{}`` means "no variations by
    default"). When the setting is absent (or ``None``) the built-in
    ``DEFAULT_VARIATIONS`` are used. Read at field creation, i.e. when models are
    imported, so settings are always configured by then.
    """
    configured = getattr(settings, DEFAULT_VARIATIONS_SETTING, None)
    if configured is None:
        return DEFAULT_VARIATIONS
    if not isinstance(configured, dict):
        raise ImproperlyConfigured(
            "settings.%s must be a dict of variations (e.g. "
            '{"thumbnail": {"width": 100, "height": 100, "crop": True}}), got %s'
            % (DEFAULT_VARIATIONS_SETTING, type(configured))
        )
    return configured


class StdImageFileDescriptor(ImageFileDescriptor):
    """The variation property of the field is accessible in instance cases."""

    def __set__(self, instance, value):
        super().__set__(instance, value)
        self.field.set_variations(instance)


class StdImageFieldFile(ImageFieldFile):
    """Like ImageFieldFile but handles variations."""

    def save(self, name, content, save=True):
        super().save(name, content, save)
        render_variations = self.field.render_variations
        if callable(render_variations):
            render_variations = render_variations(
                file_name=self.name,
                variations=self.field.variations,
                storage=self.storage,
            )
        if not isinstance(render_variations, bool):
            msg = (
                '"render_variations" callable expects a boolean return value,'
                " but got %s"
            ) % type(render_variations)
            raise TypeError(msg)
        if render_variations:
            self.render_variations()
        self.field.set_variations(self.instance)

    @staticmethod
    def is_smaller(img, variation):
        w, h = variation["width"], variation["height"]
        if w is None and h is None:
            return False
        if w is None:
            return img.size[1] > h
        if h is None:
            return img.size[0] > w
        return img.size[0] > w or img.size[1] > h

    def render_variations(self, replace=True):
        """Render all image variations and saves them to the storage."""
        for _, variation in self.field.variations.items():
            self.render_variation(self.name, variation, replace, self.storage)

    @classmethod
    def render_variation(
        cls, file_name, variation, replace=True, storage=default_storage
    ):
        """Render an image variation and saves it to the storage."""
        variation_name = cls.get_variation_name(file_name, variation["name"])
        file_overwrite = getattr(storage, "file_overwrite", False)
        if not replace and storage.exists(variation_name):
            logger.info('File "%s" already exists.', variation_name)
            return variation_name
        elif replace and not file_overwrite and storage.exists(variation_name):
            logger.warning(
                'File "%s" already exists and will be overwritten.', variation_name
            )
            storage.delete(variation_name)

        with storage.open(file_name) as f:
            with Image.open(f) as img:
                img, save_kargs = cls.process_variation(variation, image=img)
                with BytesIO() as file_buffer:
                    img.save(file_buffer, **save_kargs)
                    f = ContentFile(file_buffer.getvalue())
                    storage.save(variation_name, f)
        return variation_name

    @classmethod
    def process_variation(cls, variation, image):
        """Process variation before actual saving."""
        resample = variation["resample"]

        if cls.is_smaller(image, variation):
            factor = 1
            target_w = variation["width"] or float("inf")
            target_h = variation["height"] or float("inf")
            while (
                image.size[0] / factor > 2 * target_w
                and image.size[1] * 2 / factor > 2 * target_h
            ):
                factor *= 2
            if factor > 1:
                image.thumbnail(
                    (int(image.size[0] / factor), int(image.size[1] / factor)),
                    resample=resample,
                )

            size = variation["width"], variation["height"]
            size = tuple(int(i) if i is not None else i for i in size)

            if variation["crop"]:
                image = ImageOps.fit(image, size, method=resample)
            else:
                # thumbnail() requires finite dimensions; replace None (unconstrained
                # axis) with a large sentinel so PIL scales proportionally.
                thumb_size = tuple(i if i is not None else 2**16 for i in size)
                image.thumbnail(thumb_size, resample=resample)

        image = ImageOps.exif_transpose(image)

        # WebP supports RGB and RGBA. Preserve alpha when the source has transparency;
        # otherwise use RGB for a smaller output file.
        has_alpha = image.mode in ("RGBA", "LA", "PA") or (
            image.mode == "P" and "transparency" in image.info
        )
        image = image.convert("RGBA" if has_alpha else "RGB")

        save_kargs = {
            "format": "WEBP",
            "quality": 85,  # near-lossless for photos; good size/quality balance
            "method": 4,  # compression effort 0-6: 4 is the balanced default
        }
        save_kargs.update(variation.get("kwargs", {}))
        return image, save_kargs

    @classmethod
    def get_variation_name(cls, file_name, variation_name):
        """Return the variation file name based on the variation."""
        path, _ = os.path.splitext(file_name)
        path, file_name = os.path.split(path)
        file_name = f"{file_name}.{variation_name}.webp"
        return os.path.join(path, file_name)

    def delete(self, save=True):
        self.delete_variations()
        super().delete(save)

    def delete_variations(self):
        if not self.name:
            return
        for variation in self.field.variations:
            variation_name = self.get_variation_name(self.name, variation)
            self.storage.delete(variation_name)

    def __getstate__(self):
        state = super().__getstate__()
        state["variations"] = {}
        for variation_name in self.field.variations:
            if variation := getattr(self, variation_name, None):
                variation_state = variation.__getstate__()
                state["variations"][variation_name] = variation_state
        return state

    def __setstate__(self, state):
        variations = state["variations"]
        state.pop("variations")
        super().__setstate__(state)
        for key, value in variations.items():
            field_cls = ImageFieldFile
            field = field_cls.__new__(field_cls)
            setattr(self, key, field)
            getattr(self, key).__setstate__(value)


class StdImageField(ImageField):
    """
    Django ImageField that is able to create different size variations.

    Extra features are:

    -   Django-Storages compatible (S3)
    -   Access thumbnails on model level, no template tags required
    -   Preserves original image
    -   Asynchronous rendering (Celery & Co)
    -   Multi threading and processing for optimum performance
    -   Restrict accepted image dimensions
    -   Rename files to a standardized name (using a callable upload_to)

    """

    descriptor_class = StdImageFileDescriptor
    attr_class = StdImageFieldFile
    def_variation = {
        "width": None,
        "height": None,
        "crop": False,
        "resample": Resampling.LANCZOS,
    }

    def __init__(
        self,
        verbose_name=None,
        name=None,
        variations=None,
        render_variations=True,
        force_min_size=False,
        delete_orphans=False,
        **kwargs,
    ):
        """
        Standardized ImageField for Django.

        Usage::

            StdImageField(
                upload_to='PATH',
                variations={
                    'thumbnail': {"width", "height", "crop", "resample"},
                },
                delete_orphans=True,
            )

        Args:
            variations (dict):
                Different size variations of the image. When omitted, the project's
                ``settings.STDIMAGE_DEFAULT_VARIATIONS`` is used, or the built-in
                defaults when that setting is not defined. Pass ``{}`` for none.
            render_variations (bool, callable):
                Boolean or callable that returns a boolean. If True, the built-in
                image render will be used. The callable gets passed the ``app_name``,
                ``model``, ``field_name`` and ``pk``. Default: ``True``
            delete_orphans (bool):
                If ``True``, files orphaned files will be removed in case a new file
                is assigned or the field is cleared. This will only remove work for
                Django forms. If you unassign or reassign a field in code, you will
                need to remove the orphaned files yourself.

        """
        if variations is None:
            variations = get_default_variations()
        elif not variations:
            variations = {}
        if not isinstance(variations, dict):
            msg = ('"variations" expects a dict,' " but got %s") % type(variations)
            raise TypeError(msg)
        if not (isinstance(render_variations, bool) or callable(render_variations)):
            msg = (
                '"render_variations" excepts a boolean or callable,' " but got %s"
            ) % type(render_variations)
            raise TypeError(msg)

        self._variations = variations
        self.force_min_size = force_min_size
        self.render_variations = render_variations
        self.variations = {}
        self.delete_orphans = delete_orphans

        for nm, prm in list(variations.items()):
            self.add_variation(nm, prm)

        if self.variations and self.force_min_size:
            # A missing width/height (None) means "unconstrained on this axis".
            self.min_size = (
                max(v["width"] or 0 for v in self.variations.values()),
                max(v["height"] or 0 for v in self.variations.values()),
            )

        kwargs.setdefault("max_length", 500)
        super().__init__(verbose_name=verbose_name, name=name, **kwargs)

    def add_variation(self, name, params):
        variation = self.def_variation.copy()
        variation["kwargs"] = {}
        if isinstance(params, (list, tuple)):
            variation.update(dict(zip(("width", "height", "crop", "kwargs"), params)))
        else:
            variation.update(params)
        variation["name"] = name
        self.variations[name] = variation

    def set_variations(self, instance=None, **kwargs):
        """
        Create a "variation" object as attribute of the ImageField instance.

        Variation attribute will be of the same class as the original image, so
        "path", "url"... properties can be used

        :param instance: FileField
        """
        deferred_field = self.name in instance.get_deferred_fields()
        if not deferred_field and getattr(instance, self.name):
            field = getattr(instance, self.name)
            if field._committed:
                for name, variation in list(self.variations.items()):
                    variation_name = self.attr_class.get_variation_name(
                        field.name, variation["name"]
                    )
                    variation_field = ImageFieldFile(instance, self, variation_name)
                    setattr(field, name, variation_field)

    def post_delete_callback(self, sender, instance, **kwargs):
        getattr(instance, self.name).delete(False)

    def contribute_to_class(self, cls, name):
        """Generate all operations on specified signals."""
        super().contribute_to_class(cls, name)
        self._old_attname = f"_old_{self.name}"
        signals.post_init.connect(self.set_variations, sender=cls)
        if self.delete_orphans:
            signals.post_delete.connect(self.post_delete_callback, sender=cls)

    def validate(self, value, model_instance):
        super().validate(value, model_instance)
        if self.force_min_size:
            # MinSizeValidator reads 0 as "infinite", so pass 1 for an unconstrained axis.
            MinSizeValidator(self.min_size[0] or 1, self.min_size[1] or 1)(value)

    def save_form_data(self, instance, data):
        if self.delete_orphans and (data is False or data is not None):
            file = getattr(instance, self.name)
            if file and file._committed and file != data:
                # Store the old file which should be deleted if the new one is valid
                setattr(instance, self._old_attname, file)
        super().save_form_data(instance, data)

    def pre_save(self, model_instance, add):
        if hasattr(model_instance, self._old_attname):
            # Delete the old file and its variations from the storage
            old_file = getattr(model_instance, self._old_attname)
            old_file.delete_variations()
            old_file.storage.delete(old_file.name)
            delattr(model_instance, self._old_attname)
        return super().pre_save(model_instance, add)

    def deconstruct(self):
        # Variations do not change the schema (the column only stores the original's
        # path), so they are not written into migrations. Old migrations that pass
        # ``variations=`` still load: the constructor keeps accepting it.
        name, path, args, kwargs = super().deconstruct()
        kwargs.pop("variations", None)
        return name, path, args, {**kwargs, "force_min_size": self.force_min_size}

    def clone(self):
        """Return an uninitialized copy of the field that keeps its variations.

        ``Field.clone()`` rebuilds the field from ``deconstruct()``, which no
        longer carries ``variations``; without this the copy would silently fall
        back to the default variation set.
        """
        name, path, args, kwargs = self.deconstruct()
        if "variations" in kwargs:  # a subclass put them back into deconstruct()
            return self.__class__(*args, **kwargs)
        try:
            return self.__class__(*args, variations=self._variations, **kwargs)
        except TypeError:
            # A subclass that passes its own ``variations`` to super().__init__()
            # (and therefore had to drop them from deconstruct() under v1.2.0)
            # rejects a second one: rebuild it the way Field.clone() does.
            return self.__class__(*args, **kwargs)


class JPEGFieldFile(StdImageFieldFile):
    @classmethod
    def get_variation_name(cls, file_name, variation_name):
        path = super().get_variation_name(file_name, variation_name)
        path, ext = os.path.splitext(path)
        return "%s.jpeg" % path

    @classmethod
    def process_variation(cls, variation, image):
        """Process variation before actual saving."""
        save_kargs = {}
        file_format = "JPEG"
        save_kargs["format"] = file_format

        resample = variation["resample"]

        width = image.size[0] if variation["width"] is None else variation["width"]
        height = image.size[1] if variation["height"] is None else variation["height"]

        factor = 1
        while (
            image.size[0] / factor > 2 * width
            and image.size[1] * 2 / factor > 2 * height
        ):
            factor *= 2
        if factor > 1:
            image.thumbnail(
                (int(image.size[0] / factor), int(image.size[1] / factor)),
                resample=resample,
            )

        size = width, height
        size = tuple(int(i) if i is not None else i for i in size)

        # http://stackoverflow.com/a/21669827
        image = image.convert("RGB")
        save_kargs["optimize"] = True
        save_kargs["quality"] = "web_high"
        if size[0] * size[1] > 10000:  # roughly <10kb
            save_kargs["progressive"] = True

        if variation["crop"]:
            image = ImageOps.fit(image, size, method=resample)
        else:
            image.thumbnail(size, resample=resample)

        save_kargs.update(variation.get("kwargs", {}))

        return image, save_kargs


class JPEGField(StdImageField):
    attr_class = JPEGFieldFile
