"""Image processing fixes: EXIF orientation, colour profiles, sharpening, caching."""

from io import BytesIO

import pytest
from PIL import Image, ImageOps
from PIL.JpegImagePlugin import JpegImageFile

from stdimage.models import StdImageFieldFile

from .images import (
    encode,
    jpeg_with,
    make_variation,
    pattern_image,
    quadrant_image,
    render_bytes,
)
from .legacy_v120 import LegacyFile, legacy_render


def opened(data):
    image = Image.open(BytesIO(data))
    image.load()
    return image


def render_image(src, params):
    return opened(render_bytes(StdImageFieldFile, src, make_variation(params)))


def close(a, b, tolerance=40):
    return all(abs(x - y) <= tolerance for x, y in zip(a, b))


class TestExifOrientation:
    def test_exif_orientation6_width(self):
        src = jpeg_with((400, 300), orientation=6)
        assert render_image(src, {"width": 200}).size == (200, 267)

    def test_exif_orientation6_height(self):
        src = jpeg_with((400, 300), orientation=6)
        assert render_image(src, {"height": 200}).size == (150, 200)

    def test_exif_orientation6_crop(self):
        src = jpeg_with((400, 300), orientation=6)
        assert render_image(src, (160, 90, True)).size == (160, 90)

    @pytest.mark.parametrize("orientation", range(1, 9))
    @pytest.mark.parametrize("params", [{"width": 100}, (100, 50, True), (None, None)])
    def test_exif_corner_colour(self, orientation, params):
        source = quadrant_image((400, 200))
        src = jpeg_with(image=source, orientation=orientation)
        expected = ImageOps.exif_transpose(Image.open(BytesIO(src)))
        result = render_image(src, params)
        if params == (None, None):
            assert result.size == expected.size
        w, h = result.size
        ew, eh = expected.size
        for fx, fy in [(0.1, 0.1), (0.9, 0.1), (0.1, 0.9), (0.9, 0.9)]:
            got = result.getpixel((int(w * fx), int(h * fy)))
            want = expected.getpixel((int(ew * fx), int(eh * fy)))
            assert close(got, want), (orientation, (fx, fy), got, want)

    @pytest.mark.parametrize("orientation", [3, 8])
    def test_other_orientations_sizes(self, orientation):
        src = jpeg_with((400, 300), orientation=orientation)
        expected = (200, 150) if orientation == 3 else (200, 267)
        assert render_image(src, {"width": 200}).size == expected

    @pytest.mark.parametrize("orientation", [None, 1])
    def test_no_exif_dims_unchanged(self, orientation):
        src = jpeg_with((400, 300), orientation=orientation)
        for params in ({"width": 200}, (160, 90, True), {"height": 100}):
            variation = make_variation(params)
            assert render_bytes(StdImageFieldFile, src, variation) == legacy_render(
                LegacyFile, src, variation
            )

    def test_output_has_no_orientation(self):
        src = jpeg_with((400, 300), orientation=6)
        result = render_image(src, {"width": 200, "format": "JPEG"})
        assert result.getexif().get(0x0112) is None

    def test_draft_used_for_rotated_jpeg(self, monkeypatch):
        calls = []
        original = JpegImageFile.draft

        def spy(self, mode, size):
            calls.append((mode, size, self._im is None))
            return original(self, mode, size)

        monkeypatch.setattr(JpegImageFile, "draft", spy)
        src = encode(
            pattern_image((4000, 3000)),
            "JPEG",
            exif=jpeg_exif(orientation=6),
        )
        result = render_image(src, {"width": 400})
        assert calls[0] == (None, (1067, 800), True)
        assert result.size == (400, 533)

    def test_no_draft_for_small_ratio(self, monkeypatch):
        calls = []
        monkeypatch.setattr(
            JpegImageFile, "draft", lambda self, mode, size: calls.append(size)
        )
        src = jpeg_with((400, 300), orientation=6)
        assert render_image(src, {"width": 200}).size == (200, 267)
        assert calls == []


def jpeg_exif(orientation):
    exif = Image.Exif()
    exif[0x0112] = orientation
    return exif.tobytes()
