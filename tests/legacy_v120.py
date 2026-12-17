"""Verbatim copy of the django-stdimage v1.2.0 image processing.

``LegacyFile.is_smaller`` / ``LegacyFile.process_variation`` and
``LegacyJPEGFile.process_variation`` are copied unchanged from
``git show v1.2.0:stdimage/models.py`` (``test_legacy_copy_is_verbatim`` checks
it). They are the reference for the byte-identity tests: comparing against the old
code rather than stored hashes keeps the tests independent of the libwebp build.
"""

from io import BytesIO

from PIL import Image, ImageOps


class LegacyFile:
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


class LegacyJPEGFile(LegacyFile):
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


def legacy_render(cls, src_bytes, variation):
    """Render like v1.2.0 ``render_variation`` (lines 125-131) and return bytes."""
    with BytesIO(src_bytes) as f:
        with Image.open(f) as img:
            img, save_kargs = cls.process_variation(variation, image=img)
            with BytesIO() as file_buffer:
                img.save(file_buffer, **save_kargs)
                return file_buffer.getvalue()
