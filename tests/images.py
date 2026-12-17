"""Image helpers shared by the tests."""

import struct
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage
from PIL import ExifTags, Image, ImageCms, ImageDraw

from stdimage.models import StdImageField

SOURCE_NAME = "src/photo.jpg"


def pattern_image(size, mode="RGB"):
    """Return a deterministic, non-flat image, so resampling differences show.

    Red grows along x, green along y, blue is a checkerboard. ``RGBA``/``LA`` get a
    partial alpha gradient, ``P`` a palette with a transparent index.
    """
    width, height = size
    gradient = Image.linear_gradient("L")
    red = gradient.rotate(90).resize(size)
    green = gradient.resize(size)
    blue = Image.new("L", size, 40)
    draw = ImageDraw.Draw(blue)
    step = max(1, min(size) // 8)
    for x in range(0, width, step):
        for y in range(0, height, step):
            if (x // step + y // step) % 2:
                draw.rectangle((x, y, x + step - 1, y + step - 1), fill=220)
    image = Image.merge("RGB", (red, green, blue))
    if mode == "RGB":
        return image
    if mode in ("RGBA", "LA"):
        alpha = gradient.rotate(-90).resize(size)
        image = image.convert("RGBA")
        image.putalpha(alpha)
        return image.convert(mode)
    if mode == "P":
        image = image.quantize(colors=64)
        image.info["transparency"] = 0
        return image
    return image.convert(mode)


def quadrant_image(size):
    """Return an image with four flat quadrants: red, green / blue, white."""
    width, height = size
    image = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width // 2 - 1, height // 2 - 1), fill=(255, 0, 0))
    draw.rectangle((width // 2, 0, width - 1, height // 2 - 1), fill=(0, 255, 0))
    draw.rectangle((0, height // 2, width // 2 - 1, height - 1), fill=(0, 0, 255))
    return image


def encode(image, fmt, **save_kwargs):
    """Encode ``image`` as ``fmt`` and return the bytes."""
    with BytesIO() as buffer:
        image.save(buffer, format=fmt, **save_kwargs)
        return buffer.getvalue()


def jpeg_with(
    size=(400, 300),
    orientation=None,
    icc=None,
    exif_extra=None,
    xmp=None,
    image=None,
    mode="RGB",
):
    """Return JPEG bytes with optional EXIF orientation, ICC profile, EXIF tags, XMP."""
    if image is None:
        image = pattern_image(size, mode)
    save_kwargs = {"quality": 95}
    exif = Image.Exif()
    if orientation is not None:
        exif[ExifTags.Base.Orientation] = orientation
    for tag, value in (exif_extra or {}).items():
        exif[tag] = value
    if len(exif):
        save_kwargs["exif"] = exif.tobytes()
    if icc is not None:
        save_kwargs["icc_profile"] = icc
    if xmp is not None:
        save_kwargs["xmp"] = xmp
    return encode(image, "JPEG", **save_kwargs)


def srgb_icc():
    """Return the bytes of the littlecms built-in sRGB profile."""
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _s15fixed16(value):
    return struct.pack(">i", round(value * 65536))


def gray_icc(gamma=1.8, description="Gray test"):
    """Return a minimal ICC v2 Gray profile with a gamma curve.

    lcms maps gray 100 in this profile (gamma 1.8) to about (119, 119, 119) in sRGB.
    """
    text = description.encode("ascii") + b"\0"
    d50 = _s15fixed16(0.9642) + _s15fixed16(1.0) + _s15fixed16(0.8249)
    tags = [
        (
            b"desc",
            b"desc\0\0\0\0"
            + struct.pack(">I", len(text))
            + text
            + struct.pack(">IIHB", 0, 0, 0, 0)
            + b"\0" * 67,
        ),
        (b"wtpt", b"XYZ \0\0\0\0" + d50),
        (b"kTRC", b"curv\0\0\0\0" + struct.pack(">IH", 1, round(gamma * 256))),
        (b"cprt", b"text\0\0\0\0No copyright\0"),
    ]
    offset = 128 + 4 + 12 * len(tags)
    table = data = b""
    for signature, body in tags:
        table += struct.pack(">4sII", signature, offset + len(data), len(body))
        data += body + b"\0" * (-len(body) % 4)
    header = struct.pack(
        ">I4sI4s4s4s",
        offset + len(data),
        b"lcms",
        0x02100000,
        b"mntr",
        b"GRAY",
        b"XYZ ",
    )
    header += b"\0" * 12 + b"acsp" + b"\0" * 28 + d50
    header += b"\0" * (128 - len(header))
    return header + struct.pack(">I", len(tags)) + table + data


def _icc_tags(data):
    (count,) = struct.unpack(">I", data[128:132])
    tags = {}
    for i in range(count):
        entry = data[132 + 12 * i : 144 + 12 * i]
        signature, offset, length = struct.unpack(">4sII", entry)
        tags[signature] = (offset, length)
    return tags


def swapped_rgb_icc():
    """Return a valid non-sRGB RGB profile: sRGB with the red/green primaries swapped.

    lcms maps (200, 10, 30) in this profile to about (10, 200, 30) in sRGB, and its
    description does not mention "sRGB".
    """
    data = bytearray(srgb_icc())
    tags = _icc_tags(bytes(data))
    (r_offset, r_length), (g_offset, g_length) = tags[b"rXYZ"], tags[b"gXYZ"]
    assert r_length == g_length == 20, (r_length, g_length)
    red = bytes(data[r_offset : r_offset + 20])
    green = bytes(data[g_offset : g_offset + 20])
    data[r_offset : r_offset + 20] = green
    data[g_offset : g_offset + 20] = red
    old, new = "sRGB built-in".encode("utf-16-be"), "Swap RGB test".encode("utf-16-be")
    assert bytes(data).count(old) == 1
    return bytes(data).replace(old, new)


def make_variation(params, name="v", field_class=StdImageField):
    """Return the normalized variation dict a field builds from ``params``."""
    return field_class(variations={name: params}).variations[name]


def render_file(file_cls, src_bytes, variation, source_name=SOURCE_NAME):
    """Render through ``file_cls.render_variation`` into a fresh in-memory storage.

    Return ``(variation file name, bytes)``.
    """
    storage = InMemoryStorage()
    storage.save(source_name, ContentFile(src_bytes))
    name = file_cls.render_variation(source_name, variation, True, storage)
    with storage.open(name) as f:
        return name, f.read()


def render_bytes(file_cls, src_bytes, variation):
    """Render a variation as ``render_file`` does and return only the bytes."""
    return render_file(file_cls, src_bytes, variation)[1]
