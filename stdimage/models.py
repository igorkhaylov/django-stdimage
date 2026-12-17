import logging
import math
import os
import warnings
from io import BytesIO

from django.conf import settings
from django.core import checks
from django.core.exceptions import ImproperlyConfigured
from django.core.files.base import ContentFile, File
from django.core.files.storage import default_storage
from django.db.models import signals
from django.db.models.fields.files import (
    ImageField,
    ImageFieldFile,
    ImageFileDescriptor,
)
from PIL import ExifTags, Image, ImageCms, ImageFile, ImageFilter, ImageOps, features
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


# Output formats a variation can request with the top-level ``format`` key.
#   ext         — extension of the variation file
#   feature     — name for ``PIL.features.check()`` (system check stdimage.E001)
#   mode        — "rgb_alpha": RGBA when the image has alpha, else RGB;
#                 "flatten": RGB, alpha composited onto white;
#                 "keep": keep the image mode when the format can store it
#   save_kwargs — defaults for ``Image.save()``; ``variation["kwargs"]`` wins
# A variation without ``format`` keeps the v1.2.0 behaviour (WebP q85 method 4 in a
# ``.webp`` file, ``kwargs["format"]`` may still switch the encoder) and never reads
# this table.
FORMATS = {
    "WEBP": {
        "ext": "webp",
        "feature": "webp",
        "mode": "rgb_alpha",
        "save_kwargs": {"quality": 85, "method": 4},
    },
    "AVIF": {
        "ext": "avif",
        "feature": "avif",
        "mode": "rgb_alpha",
        "save_kwargs": {"quality": 60, "speed": 6},
    },
    "JPEG": {
        "ext": "jpeg",
        "feature": "jpg",
        "mode": "flatten",
        "save_kwargs": {"quality": 85, "optimize": True, "progressive": True},
    },
    "PNG": {
        "ext": "png",
        "feature": "zlib",
        "mode": "keep",
        "save_kwargs": {"optimize": True},
    },
}

# Name of the Django setting that turns the conversion of ICC-profiled images to
# sRGB on or off (default: on). Read at render time.
CONVERT_TO_SRGB_SETTING = "STDIMAGE_CONVERT_TO_SRGB"

# Every extension a variation file can have.
VARIATION_EXTENSIONS = frozenset(spec["ext"] for spec in FORMATS.values())

# Keys of the ``sharpen`` variation option (``PIL.ImageFilter.UnsharpMask``).
SHARPEN_PARAMS = ("radius", "percent", "threshold")
_SHARPEN_TYPES = {"radius": (int, float), "percent": (int,), "threshold": (int,)}

# Image modes PNG can store as they are.
_PNG_MODES = frozenset({"1", "L", "LA", "I", "I;16", "P", "RGB", "RGBA"})


def normalize_format(value):
    """Return the upper-cased variation format, or ``None`` when it is not set.

    Raise ``ValueError`` for anything that is not a known format name.
    """
    if value is None:
        return None
    if not isinstance(value, str) or value.upper() not in FORMATS:
        raise ValueError(
            "Unknown variation format %r. Supported formats: %s"
            % (value, ", ".join(sorted(FORMATS)))
        )
    return value.upper()


def get_variation_format(variation):
    """Return the normalized top-level ``format`` of a variation, or ``None``.

    Works on raw variation dicts too (e.g. after a JSON round trip through a task
    queue): lower-case values and missing keys are fine. Raise ``ValueError`` when
    the top-level ``format`` and the legacy ``kwargs["format"]`` disagree.
    """
    fmt = normalize_format(variation.get("format"))
    legacy = (variation.get("kwargs") or {}).get("format")
    if fmt is not None and legacy is not None and str(legacy).upper() != fmt:
        raise ValueError(
            'Variation "%s": "format" is %r but kwargs["format"] is %r. '
            'Remove kwargs["format"].' % (variation.get("name"), fmt, legacy)
        )
    return fmt


def _has_alpha(image):
    return image.mode in ("RGBA", "LA", "PA") or (
        image.mode == "P" and "transparency" in image.info
    )


def _exif_orientation(image):
    """Return the EXIF orientation (1-8) without decoding JPEG pixels."""
    return image.getexif().get(ExifTags.Base.Orientation, 1)


def _draft_for_variation(image, variation, orientation):
    """Let a JPEG decode at a reduced scale that still covers the variation.

    ``exif_transpose()`` loads the image, which cancels any later ``draft()``, so
    this runs before it, on the stored (not displayed) orientation. The size hint
    keeps the 2x margin ``Image.thumbnail()`` uses. A no-op for non-JPEG images.
    """
    width, height = variation["width"], variation["height"]
    if not (width or height):
        return
    stored_w, stored_h = image.size
    swap = orientation in (5, 6, 7, 8)
    display_w, display_h = (stored_h, stored_w) if swap else (stored_w, stored_h)
    if variation["crop"]:
        if not (width and height):
            return
        ratio = max(width / display_w, height / display_h)
    else:
        ratio = min(
            width / display_w if width else math.inf,
            height / display_h if height else math.inf,
        )
    if ratio >= 0.5:
        return
    hint = (math.ceil(display_w * ratio * 2), math.ceil(display_h * ratio * 2))
    if swap:
        hint = hint[::-1]
    image.draft(None, hint)


_lcms_warned = False


def _warn_no_lcms_once():
    global _lcms_warned
    if not _lcms_warned:
        _lcms_warned = True
        logger.warning(
            "Pillow is built without littlecms2: images with an ICC profile are not"
            " converted to sRGB (set %s = False to silence this warning).",
            CONVERT_TO_SRGB_SETTING,
        )


# Image modes that a profile of each ICC colour space describes.
_ICC_COLOR_SPACE_MODES = {
    "RGB": ("RGB", "RGBA"),
    "GRAY": ("L", "LA"),
    "CMYK": ("CMYK",),
}


def _drop_icc(image, message, *args):
    logger.warning(message + " The ICC profile is dropped.", *args)
    image.info.pop("icc_profile", None)
    return image


def _convert_to_srgb(image, has_alpha):
    """Convert an image with a non-sRGB ICC profile to sRGB and drop the profile.

    WebP and JPEG output never carried the profile (their encoders only take it as
    a save argument), AVIF and PNG did, so the same source rendered differently per
    format. After this every format gets the same sRGB pixels and no profile. A
    profile that cannot be applied (unreadable, or for another colour space than
    the image's) is dropped with a warning: it would contradict the output pixels.
    """
    icc = image.info.get("icc_profile")
    if not icc or not getattr(settings, CONVERT_TO_SRGB_SETTING, True):
        return image
    if not features.check("littlecms2"):
        _warn_no_lcms_once()
        return image
    try:
        source_profile = ImageCms.ImageCmsProfile(BytesIO(icc))
        description = ImageCms.getProfileDescription(source_profile) or ""
        color_space = source_profile.profile.xcolor_space.strip().upper()
    except (OSError, ImageCms.PyCMSError) as exc:
        return _drop_icc(image, "Ignoring an unreadable ICC profile: %s.", exc)
    if "srgb" in description.lower():
        # The pixels already are sRGB: only the (redundant) profile goes.
        image.info.pop("icc_profile", None)
        return image
    if image.mode not in ("RGB", "RGBA", "CMYK", "L") and not (
        image.mode == "LA" and color_space == "GRAY"
    ):
        image = image.convert("RGBA" if has_alpha else "RGB")
    if image.mode not in _ICC_COLOR_SPACE_MODES.get(color_space, ()):
        return _drop_icc(
            image,
            "Could not convert the image to sRGB: its %s ICC profile does not"
            " match the image mode %s.",
            color_space,
            image.mode,
        )
    if image.mode == "LA":
        # LittleCMS converts gray to RGB but not gray+alpha: convert the gray
        # channel and put the untouched alpha back.
        source, alpha, output_mode = image.convert("L"), image.getchannel("A"), "RGB"
    else:
        source, alpha = image, None
        output_mode = "RGBA" if image.mode == "RGBA" else "RGB"
    try:
        converted = ImageCms.profileToProfile(
            source,
            source_profile,
            ImageCms.createProfile("sRGB"),
            outputMode=output_mode,
        )
    except (ImageCms.PyCMSError, OSError, ValueError) as exc:
        return _drop_icc(image, "Could not convert the image to sRGB: %s.", exc)
    if alpha is not None:
        converted.putalpha(alpha)
    # profileToProfile() stores the sRGB profile in info; it is not needed.
    converted.info.pop("icc_profile", None)
    return converted


def _validate_sharpen(name, value):
    if not isinstance(value, dict):
        raise ValueError(
            f'Variation "{name}": "sharpen" expects a dict with the keys'
            f" {', '.join(SHARPEN_PARAMS)}, got {type(value).__name__}."
        )
    unknown = sorted(set(value) - set(SHARPEN_PARAMS))
    if unknown:
        raise ValueError(
            f'Variation "{name}": unknown "sharpen" key(s) {unknown}.'
            f" Allowed: {', '.join(SHARPEN_PARAMS)}."
        )
    for key, param in value.items():
        if isinstance(param, bool) or not isinstance(param, _SHARPEN_TYPES[key]):
            expected = " or ".join(t.__name__ for t in _SHARPEN_TYPES[key])
            raise ValueError(
                f'Variation "{name}": "sharpen" {key} expects {expected},'
                f" got {param!r}."
            )


def _sharpen(image, params, has_alpha):
    """Apply an unsharp mask to the colour channels; alpha is left untouched."""
    unsharp_mask = ImageFilter.UnsharpMask(**params)
    if image.mode not in ("L", "LA", "RGB", "RGBA"):
        image = image.convert("RGBA" if has_alpha else "RGB")
    if image.mode in ("LA", "RGBA"):
        alpha = image.getchannel("A")
        sharpened = image.convert(image.mode[:-1]).filter(unsharp_mask)
        sharpened.putalpha(alpha)
        return sharpened
    return image.filter(unsharp_mask)


def _convert_mode(image, fmt, has_alpha):
    """Convert the image to a mode the output format can store."""
    policy = FORMATS[fmt]["mode"] if fmt is not None else "rgb_alpha"
    if policy == "flatten":
        if not has_alpha:
            return image.convert("RGB")
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(background, rgba).convert("RGB")
    if policy == "keep" and image.mode in _PNG_MODES:
        return image
    # WebP and AVIF support RGB and RGBA. Preserve alpha when the source has
    # transparency; otherwise use RGB for a smaller output file.
    return image.convert("RGBA" if has_alpha else "RGB")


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


class SourceCachingStorage:
    """Proxy a storage and read one source file at most once.

    ``open(file_name)`` reads the source from the real storage on first use (so
    nothing is downloaded when every variation already exists and is skipped)
    and then returns a fresh in-memory file per call. Every other call (``exists``,
    ``save``, ``delete``, other names or modes, attributes) goes to the wrapped
    storage. Used by ``render_variations`` so that N variations cost one read of
    the original instead of N.
    """

    def __init__(self, storage, file_name):
        self._storage = storage
        self._file_name = file_name
        self._content = None
        self._source_name = file_name

    def open(self, name, mode="rb"):
        if name != self._file_name or mode != "rb":
            return self._storage.open(name, mode)
        if self._content is None:
            with self._storage.open(name, mode) as f:
                self._content = f.read()
                self._source_name = getattr(f, "name", None) or name
        # Named like the file the storage returns (e.g. the absolute path on a
        # FileSystemStorage), so "cannot identify image file <File: ...>" names it.
        return File(BytesIO(self._content), name=self._source_name)

    def __getattr__(self, attr):
        try:
            storage = self.__dict__["_storage"]
        except KeyError:
            raise AttributeError(attr) from None
        return getattr(storage, attr)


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
        storage = SourceCachingStorage(self.storage, self.name)
        for variation in self.field.variations.values():
            self.render_variation(self.name, variation, replace, storage)

    @classmethod
    def render_variation(
        cls, file_name, variation, replace=True, storage=default_storage
    ):
        """Render an image variation and saves it to the storage."""
        variation_name = cls.get_variation_file_name(file_name, variation)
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
        fmt = get_variation_format(variation)

        # Rotated or mirrored photos (EXIF orientation 2-8) are transposed before
        # the resize, so width, height and crop apply to the image as displayed.
        # Other images keep the v1.2.0 order, which keeps their output identical.
        orientation = _exif_orientation(image)
        transposed = orientation in range(2, 9)
        if transposed:
            _draft_for_variation(image, variation, orientation)
            image = ImageOps.exif_transpose(image)

        resized = cls.is_smaller(image, variation)
        if resized:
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

        if not transposed:
            image = ImageOps.exif_transpose(image)

        has_alpha = _has_alpha(image)
        image = _convert_to_srgb(image, has_alpha)
        image = _convert_mode(image, fmt, has_alpha)

        # Downscaling softens the image; sharpening is only applied after it.
        sharpen = variation.get("sharpen")
        if sharpen is not None and resized:
            image = _sharpen(image, sharpen, has_alpha)

        if fmt is None:
            # v1.2.0 behaviour: kwargs["format"] (deprecated) may switch the encoder.
            save_kargs = {
                "format": "WEBP",
                "quality": 85,  # near-lossless for photos; good size/quality balance
                "method": 4,  # compression effort 0-6: 4 is the balanced default
            }
            save_kargs.update(variation.get("kwargs", {}))
        else:
            save_kargs = {"format": fmt, **FORMATS[fmt]["save_kwargs"]}
            save_kargs.update(
                (key, value)
                for key, value in (variation.get("kwargs") or {}).items()
                if key != "format"
            )
        return image, save_kargs

    @classmethod
    def get_variation_name(cls, file_name, variation_name, *, ext="webp"):
        """Return the variation file name based on the variation."""
        path, _ = os.path.splitext(file_name)
        path, file_name = os.path.split(path)
        file_name = f"{file_name}.{variation_name}.{ext}"
        return os.path.join(path, file_name)

    @classmethod
    def get_variation_file_name(cls, file_name, variation):
        """Return the file name of a variation, taking its ``format`` into account.

        A variation without ``format`` calls ``get_variation_name`` exactly as v1.2.0
        did (two positional arguments), so subclasses that override it with the old
        signature keep working.
        """
        fmt = get_variation_format(variation)
        if fmt is None:
            return cls.get_variation_name(file_name, variation["name"])
        return cls.get_variation_name(
            file_name, variation["name"], ext=FORMATS[fmt]["ext"]
        )

    def delete(self, save=True):
        self.delete_variations()
        super().delete(save)

    def delete_variations(self):
        if not self.name:
            return
        for variation in self.field.variations.values():
            variation_name = self.get_variation_file_name(self.name, variation)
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
    -   Parallel re-rendering (``rendervariations --workers``)
    -   Per-variation output format (WebP, AVIF, JPEG, PNG)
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
        """Create a standardized ImageField for Django.

        Usage::

            StdImageField(
                upload_to="PATH",
                variations={
                    "thumbnail": {"width": 100, "height": 100, "crop": True},
                    "card": {"width": 640, "format": "AVIF"},
                    "large": (1920, None),
                },
                delete_orphans=True,
            )

        Args:
            variations (dict):
                Different size variations of the image. When omitted, the project's
                ``settings.STDIMAGE_DEFAULT_VARIATIONS`` is used, or the built-in
                defaults when that setting is not defined. Pass ``{}`` for none.
                A variation is a ``(width, height, crop, kwargs)`` tuple or a dict
                with the keys:

                -   ``width``, ``height`` (int or ``None`` for "unconstrained")
                -   ``crop`` (bool, default ``False``)
                -   ``resample`` (a ``PIL.Image.Resampling``, default ``LANCZOS``)
                -   ``format`` (optional: ``"WEBP"``, ``"AVIF"``, ``"JPEG"`` or
                    ``"PNG"``, case insensitive) sets the encoder, its default
                    options and the file extension. Without it variations are WebP
                    files with a ``.webp`` extension, as before.
                -   ``sharpen`` (optional dict with ``radius``, ``percent`` and
                    ``threshold``) applies an unsharp mask after downscaling.
                -   ``kwargs`` (dict) extra options for ``Image.save()``; they win
                    over the format defaults.

            render_variations (bool, callable):
                Boolean or callable that returns a boolean. If True, the built-in
                image render will be used. The callable is called with the keyword
                arguments ``file_name``, ``variations`` and ``storage`` (the
                ``rendervariations`` command also passes ``replace``) and must
                return a bool: ``True`` lets the built-in render run as well.
                Default: ``True``
            force_min_size (bool):
                If ``True``, reject uploads smaller than the largest variation
                width and height. A missing width or height does not constrain
                that axis. Default: ``False``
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
        fmt = get_variation_format(variation)
        if fmt is not None:
            variation["format"] = fmt
        else:
            # An explicit ``"format": None`` keeps the v1.2.0 dict shape.
            variation.pop("format", None)
        if "sharpen" in variation:
            if variation["sharpen"] is None:
                del variation["sharpen"]
            else:
                _validate_sharpen(name, variation["sharpen"])
        self.variations[name] = variation
        if hasattr(self, "model"):  # added after the field joined its model
            self._warn_legacy_format()

    def _warn_legacy_format(self):
        """Warn once per field about variations that set ``kwargs["format"]``.

        Only fields of real models warn: historical models that migrations build
        (module ``__fake__``) and copies made by ``clone()`` do not, so old
        migrations keep running under ``-W error`` once the models are fixed.
        """
        model = getattr(self, "model", None)
        if (
            model is None
            or model.__module__ == "__fake__"
            or getattr(self, "_legacy_format_warned", False)
        ):
            return
        names = [
            variation_name
            for variation_name, variation in self.variations.items()
            if "format" not in variation and "format" in (variation.get("kwargs") or {})
        ]
        if not names:
            return
        self._legacy_format_warned = True
        warnings.warn(
            '%s.%s: kwargs["format"] is deprecated (variation %s); set the'
            ' top-level "format" key and re-render the variations'
            " (rendervariations --replace). File names keep their current"
            " extension until then."
            % (
                model._meta.label,
                self.name,
                ", ".join(f'"{variation_name}"' for variation_name in names),
            ),
            DeprecationWarning,
            stacklevel=2,
        )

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
                    variation_name = self.attr_class.get_variation_file_name(
                        field.name, variation
                    )
                    variation_field = ImageFieldFile(instance, self, variation_name)
                    setattr(field, name, variation_field)

    def post_delete_callback(self, sender, instance, **kwargs):
        getattr(instance, self.name).delete(False)

    def contribute_to_class(self, cls, name):
        """Generate all operations on specified signals."""
        super().contribute_to_class(cls, name)
        self._warn_legacy_format()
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
        #
        # A subclass that overrides deconstruct() was written against v1.2.0, which
        # always returned ``variations``: such overrides often remove them (``del
        # kwargs["variations"]``, the pattern from the Django docs for arguments set
        # in __init__), so they keep getting them, exactly as before.
        name, path, args, kwargs = super().deconstruct()
        kwargs.pop("variations", None)
        if type(self).deconstruct is not StdImageField.deconstruct:
            kwargs["variations"] = self._variations
        return name, path, args, {**kwargs, "force_min_size": self.force_min_size}

    def check(self, **kwargs):
        return [*super().check(**kwargs), *self._check_variation_formats()]

    def _check_variation_formats(self):
        errors = []
        for variation_name, variation in self.variations.items():
            fmt = variation.get("format")
            if not fmt:
                # Variations without an explicit format are never checked, so
                # projects without e.g. libwebp keep a clean ``manage.py check``.
                continue
            feature = FORMATS[fmt]["feature"]
            if not features.check(feature):
                errors.append(
                    checks.Error(
                        f"{self.model._meta.label}.{self.name}: variation"
                        f' "{variation_name}" uses format "{fmt}", but this Pillow'
                        f' build has no "{feature}" support.',
                        hint="Install a Pillow build with this codec or change the"
                        ' variation "format".',
                        obj=self,
                        id="stdimage.E001",
                    )
                )
        return errors

    def clone(self):
        """Return an uninitialized copy of the field that keeps its variations.

        ``Field.clone()`` rebuilds the field from ``deconstruct()``, which does not
        carry ``variations`` (unless a subclass overrides it); without this the
        copy would silently fall back to the default variation set.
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


def _without_format_and_sharpen(params):
    if isinstance(params, dict) and ("format" in params or "sharpen" in params):
        return {k: v for k, v in params.items() if k not in ("format", "sharpen")}
    return params


class JPEGFieldFile(StdImageFieldFile):
    @classmethod
    def get_variation_name(cls, file_name, variation_name, *, ext="jpeg"):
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

    def __init__(self, verbose_name=None, name=None, variations=None, *args, **kwargs):
        if variations is None:
            # JPEGField always writes JPEG, as in v1.2.0 (which ignored "format").
            # The project-wide defaults are written for StdImageField and may use
            # other formats or "sharpen": those keys are dropped here, while the
            # same keys passed explicitly to a JPEGField raise.
            variations = {
                variation_name: _without_format_and_sharpen(params)
                for variation_name, params in get_default_variations().items()
            }
        super().__init__(verbose_name, name, variations, *args, **kwargs)

    def add_variation(self, name, params):
        super().add_variation(name, params)
        variation = self.variations[name]
        if variation.get("format") not in (None, "JPEG"):
            raise ValueError(
                f'Variation "{name}": JPEGField variations are always JPEG, got'
                f' format {variation["format"]!r}. Use StdImageField for other'
                " formats."
            )
        if "sharpen" in variation:
            raise ValueError(
                f'Variation "{name}": JPEGField does not support "sharpen". Use'
                ' StdImageField with "format": "JPEG" instead.'
            )
