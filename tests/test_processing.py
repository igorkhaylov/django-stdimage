"""Image processing fixes: EXIF orientation, colour profiles, sharpening, caching."""

import logging
from io import BytesIO

import pytest
from django.core.files.base import ContentFile
from PIL import (
    ExifTags,
    Image,
    ImageCms,
    ImageFilter,
    ImageOps,
    UnidentifiedImageError,
    features,
)
from PIL.JpegImagePlugin import JpegImageFile

import stdimage.models
from stdimage import utils
from stdimage.models import SourceCachingStorage, StdImageFieldFile

from .images import (
    encode,
    gray_icc,
    jpeg_with,
    make_variation,
    pattern_image,
    quadrant_image,
    render_bytes,
    srgb_icc,
    swapped_rgb_icc,
)
from .legacy_v120 import LegacyFile, legacy_render
from .models import CountingStorageModel
from .storage import CountingFileSystemStorage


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


needs_avif = pytest.mark.skipif(
    not features.check("avif"), reason="Pillow has no AVIF support"
)
RED = (200, 10, 30)


def swapped(colour, mode="RGB"):
    """Return ``colour`` converted from the swapped-primaries profile to sRGB."""
    source = ImageCms.ImageCmsProfile(BytesIO(swapped_rgb_icc()))
    image = Image.new(mode, (1, 1), colour)
    return ImageCms.profileToProfile(
        image, source, ImageCms.createProfile("sRGB"), outputMode=mode
    ).getpixel((0, 0))


def flat_icc_png(icc, colour=RED, mode="RGB", size=(200, 100)):
    return encode(Image.new(mode, size, colour), "PNG", icc_profile=icc)


class TestSRGB:
    def test_swapped_profile_helper(self):
        assert close(swapped(RED), (10, 200, 30), tolerance=3)

    @pytest.mark.parametrize("params", [{"width": 64}, {"width": 400}])
    def test_non_srgb_icc_converted(self, params):
        src = jpeg_with(
            (200, 100), icc=swapped_rgb_icc(), image=Image.new("RGB", (200, 100), RED)
        )
        decoded = Image.open(BytesIO(src)).convert("RGB").getpixel((50, 50))
        image, _ = StdImageFieldFile.process_variation(
            make_variation(params), Image.open(BytesIO(src))
        )
        assert "icc_profile" not in image.info
        assert image.getpixel((10, 10)) == swapped(decoded)

        webp = opened(render_bytes(StdImageFieldFile, src, make_variation(params)))
        assert "icc_profile" not in webp.info
        assert close(webp.getpixel((10, 10)), (10, 200, 30), tolerance=6)

    @pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
    def test_non_srgb_icc_formats(self, fmt):
        src = flat_icc_png(swapped_rgb_icc())
        result = render_image(src, {"width": 50, "format": fmt})
        assert "icc_profile" not in result.info
        assert close(result.getpixel((10, 10)), swapped(RED), tolerance=4)

    @needs_avif
    def test_non_srgb_icc_avif(self):
        src = flat_icc_png(swapped_rgb_icc())
        result = render_image(src, {"width": 50, "format": "AVIF"})
        assert "icc_profile" not in result.info
        assert close(result.getpixel((10, 10)), swapped(RED), tolerance=6)

    def test_srgb_icc_webp_byte_identical(self):
        src = jpeg_with((400, 300), icc=srgb_icc())
        for params in ({"width": 200}, {"width": 200, "format": "WEBP"}, (500, 500)):
            variation = make_variation(params)
            assert render_bytes(StdImageFieldFile, src, variation) == legacy_render(
                LegacyFile, src, make_variation({**variation, "format": None})
            )

    @needs_avif
    def test_srgb_icc_dropped_from_avif(self):
        src = jpeg_with((400, 300), icc=srgb_icc())
        result = render_image(src, {"width": 200, "format": "AVIF"})
        assert "icc_profile" not in result.info

    def test_srgb_icc_dropped_from_png(self):
        src = flat_icc_png(srgb_icc())
        result = render_image(src, {"width": 50, "format": "PNG"})
        assert "icc_profile" not in result.info
        assert result.getpixel((10, 10)) == RED

    def test_setting_off_matches_v120(self, settings):
        settings.STDIMAGE_CONVERT_TO_SRGB = False
        src = jpeg_with((400, 300), icc=swapped_rgb_icc())
        variation = make_variation({"width": 200})
        assert render_bytes(StdImageFieldFile, src, variation) == legacy_render(
            LegacyFile, src, variation
        )
        png = render_image(
            flat_icc_png(swapped_rgb_icc()), {"width": 50, "format": "PNG"}
        )
        assert png.info["icc_profile"] == swapped_rgb_icc()

    @needs_avif
    def test_setting_off_avif_keeps_icc(self, settings):
        settings.STDIMAGE_CONVERT_TO_SRGB = False
        src = flat_icc_png(swapped_rgb_icc())
        result = render_image(src, {"width": 50, "format": "AVIF"})
        assert result.info.get("icc_profile")

    def test_no_lcms_logs_warning(self, monkeypatch, caplog):
        real_check = features.check
        monkeypatch.setattr(
            "PIL.features.check", lambda name: name != "littlecms2" and real_check(name)
        )
        monkeypatch.setattr(stdimage.models, "_lcms_warned", False)
        src = jpeg_with((400, 300), icc=swapped_rgb_icc())
        variation = make_variation({"width": 200})
        with caplog.at_level(logging.WARNING, logger="stdimage.models"):
            data = render_bytes(StdImageFieldFile, src, variation)
            render_bytes(StdImageFieldFile, src, variation)
        assert data == legacy_render(LegacyFile, src, variation)
        warnings = [r for r in caplog.records if "littlecms2" in r.getMessage()]
        assert len(warnings) == 1

    def test_unreadable_profile_is_ignored(self, caplog):
        src = flat_icc_png(b"not a profile")
        with caplog.at_level(logging.WARNING, logger="stdimage.models"):
            result = render_image(src, {"width": 50})
            png = render_image(src, {"width": 50, "format": "PNG"})
        assert close(result.getpixel((10, 10)), RED, tolerance=4)
        assert any("ICC" in r.getMessage() for r in caplog.records)
        assert png.getpixel((10, 10)) == RED
        assert "icc_profile" not in png.info

    def test_gray_profile_helper(self):
        profile = ImageCms.ImageCmsProfile(BytesIO(gray_icc()))
        assert profile.profile.xcolor_space == "GRAY"
        assert "srgb" not in ImageCms.getProfileDescription(profile).lower()

    @pytest.mark.parametrize("fmt", ["PNG", "WEBP", "AVIF", None])
    def test_l_gray_profile_converted(self, fmt):
        if fmt == "AVIF" and not features.check("avif"):
            pytest.skip("Pillow has no AVIF support")
        src = flat_icc_png(gray_icc(), colour=100, mode="L")
        result = render_image(src, {"width": 50, "format": fmt})
        assert result.mode == "RGB"
        assert "icc_profile" not in result.info
        assert close(result.getpixel((10, 10)), (119, 119, 119), tolerance=3)

    @pytest.mark.parametrize("fmt", ["PNG", "WEBP"])
    def test_la_gray_profile_converted_keeps_alpha(self, fmt, caplog):
        source = Image.new("LA", (200, 100), (100, 255))
        source.paste((0, 0), (0, 0, 100, 100))
        src = encode(source, "PNG", icc_profile=gray_icc())
        with caplog.at_level(logging.WARNING, logger="stdimage.models"):
            result = render_image(src, {"width": 100, "format": fmt})
        assert not caplog.records
        assert result.mode == "RGBA"
        assert "icc_profile" not in result.info
        assert result.getpixel((10, 10))[3] == 0
        opaque = result.getpixel((90, 25))
        assert opaque[3] == 255
        assert close(opaque[:3], (119, 119, 119), tolerance=3)

    @pytest.mark.parametrize(
        "mode, colour, icc",
        [
            ("RGB", RED, gray_icc()),
            ("L", 100, swapped_rgb_icc()),
            ("CMYK", (0, 255, 255, 0), swapped_rgb_icc()),
        ],
        ids=["rgb-gray-profile", "l-rgb-profile", "cmyk-rgb-profile"],
    )
    def test_profile_for_another_colour_space_is_dropped(
        self, mode, colour, icc, caplog
    ):
        src = encode(
            Image.new(mode, (200, 100), colour),
            "JPEG" if mode == "CMYK" else "PNG",
            icc_profile=icc,
        )
        unprofiled = encode(
            Image.new(mode, (200, 100), colour), "JPEG" if mode == "CMYK" else "PNG"
        )
        for fmt in ("PNG", "WEBP"):
            with caplog.at_level(logging.WARNING, logger="stdimage.models"):
                result = render_image(src, {"width": 50, "format": fmt})
            assert "icc_profile" not in result.info
            assert (
                result.tobytes()
                == render_image(unprofiled, {"width": 50, "format": fmt}).tobytes()
            )
        assert any("does not match" in r.getMessage() for r in caplog.records)

    def test_failed_conversion_drops_the_profile(self, monkeypatch, caplog):
        def fail(*args, **kwargs):
            raise ImageCms.PyCMSError("cannot build transform")

        monkeypatch.setattr(ImageCms, "profileToProfile", fail)
        src = flat_icc_png(swapped_rgb_icc())
        with caplog.at_level(logging.WARNING, logger="stdimage.models"):
            result = render_image(src, {"width": 50, "format": "PNG"})
        assert result.getpixel((10, 10)) == RED
        assert "icc_profile" not in result.info
        assert any("cannot build transform" in r.getMessage() for r in caplog.records)

    def test_rgba_icc_keeps_alpha(self):
        source = Image.new("RGBA", (200, 100), RED + (255,))
        source.paste((0, 0, 0, 0), (0, 0, 100, 100))
        src = encode(source, "PNG", icc_profile=swapped_rgb_icc())
        for fmt in ("PNG", "WEBP"):
            result = render_image(src, {"width": 100, "format": fmt})
            assert result.mode == "RGBA"
            assert "icc_profile" not in result.info
            assert result.getpixel((10, 10))[3] == 0
            opaque = result.getpixel((90, 25))
            assert opaque[3] == 255
            assert close(opaque[:3], swapped(RED), tolerance=4)

    @pytest.mark.parametrize("fmt", ["WEBP", "AVIF", "PNG", "JPEG", None])
    def test_no_exif_xmp_in_outputs(self, fmt):
        if fmt == "AVIF" and not features.check("avif"):
            pytest.skip("Pillow has no AVIF support")
        exif = Image.Exif()
        exif[ExifTags.Base.Make] = "Canon"
        gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
        gps[ExifTags.GPS.GPSLatitudeRef] = "N"
        gps[ExifTags.GPS.GPSLatitude] = (39.0, 39.0, 0.0)
        xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF/></x:xmpmeta>'
        src = encode(pattern_image((400, 300)), "JPEG", exif=exif.tobytes(), xmp=xmp)
        params = {"width": 200} if fmt is None else {"width": 200, "format": fmt}
        result = render_image(src, params)
        assert "exif" not in result.info
        assert "xmp" not in result.info
        assert "XML:com.adobe.xmp" not in result.info
        assert dict(result.getexif()) == {}


class TestSourceCaching:
    VARIATIONS = {
        "a": make_variation((100, 75), "a"),
        "b": make_variation({"width": 50}, "b"),
        "c": make_variation((30, 30, True), "c"),
    }

    @pytest.fixture
    def storage(self, tmp_path):
        storage = CountingFileSystemStorage(location=tmp_path)
        storage.save("src/a.jpg", ContentFile(jpeg_with((400, 300))))
        storage.reset()
        return storage

    def test_source_read_once(self, storage):
        utils.render_variations("src/a.jpg", self.VARIATIONS, True, storage)
        assert storage.open_count("src/a.jpg") == 1
        for variation in self.VARIATIONS.values():
            name = StdImageFieldFile.get_variation_file_name("src/a.jpg", variation)
            with storage.open(name) as f:
                cached = f.read()
            assert cached == render_bytes(
                StdImageFieldFile, jpeg_with((400, 300)), variation
            )

    @pytest.mark.django_db
    def test_instance_render_variations_reads_once(
        self, image_upload_file, clean_media
    ):
        obj = CountingStorageModel.objects.create(image=image_upload_file)
        storage = obj.image.storage
        assert storage.open_count(obj.image.name) == 1  # rendered on save
        storage.reset()
        obj.image.render_variations(replace=True)
        assert storage.open_count(obj.image.name) == 1

    def test_no_open_when_all_exist(self, storage):
        utils.render_variations("src/a.jpg", self.VARIATIONS, True, storage)
        storage.reset()
        utils.render_variations("src/a.jpg", self.VARIATIONS, False, storage)
        assert storage.opened == []

    def test_missing_source_raises_file_not_found(self, storage):
        with pytest.raises(FileNotFoundError):
            utils.render_variations("src/missing.jpg", self.VARIATIONS, True, storage)

    def test_corrupt_source_error_names_the_file(self, storage):
        storage.save("src/broken.jpg", ContentFile(b"<html>not an image</html>"))
        # As with v1.2.0: Pillow's message shows the file the storage opened.
        expected = (
            f"cannot identify image file <File: {storage.path('src/broken.jpg')}>"
        )
        with pytest.raises(UnidentifiedImageError) as exc_info:
            utils.render_variations("src/broken.jpg", self.VARIATIONS, True, storage)
        assert str(exc_info.value) == expected

    def test_cached_file_named_like_the_storage_file(self, storage):
        proxy = SourceCachingStorage(storage, "src/a.jpg")
        with storage.open("src/a.jpg") as direct, proxy.open("src/a.jpg") as cached:
            assert repr(cached) == repr(direct)
            assert cached.size == direct.size
        with proxy.open("src/a.jpg") as again:
            assert again.name == storage.path("src/a.jpg")

    def test_proxy_passes_other_calls_through(self, storage):
        proxy = SourceCachingStorage(storage, "src/a.jpg")
        with proxy.open("src/a.jpg") as first:
            first.read()
        with proxy.open("src/a.jpg") as second:
            assert second.read()[:2] == b"\xff\xd8"  # a fresh file object
        assert storage.open_count("src/a.jpg") == 1
        proxy.open("src/a.jpg", "r+b").close()
        assert storage.open_count("src/a.jpg") == 2
        assert proxy.exists("src/a.jpg")
        assert proxy.location == storage.location
        assert not getattr(proxy, "file_overwrite", False)
        with pytest.raises(AttributeError):
            proxy.no_such_attribute


SHARPEN = {"radius": 0.6, "percent": 60, "threshold": 2}


class TestSharpen:
    def test_sharpen_applied(self):
        src = encode(pattern_image((600, 400)), "JPEG", quality=90)
        plain = make_variation({"width": 300})
        sharpened = make_variation({"width": 300, "sharpen": SHARPEN})
        assert sharpened["sharpen"] == SHARPEN

        with Image.open(BytesIO(src)) as img:
            image, save_kwargs = LegacyFile.process_variation(plain, image=img)
            image = image.filter(ImageFilter.UnsharpMask(**SHARPEN))
            expected = encode(image, save_kwargs.pop("format"), **save_kwargs)
        data = render_bytes(StdImageFieldFile, src, sharpened)
        assert data == expected
        assert data != render_bytes(StdImageFieldFile, src, plain)

    def test_sharpen_not_applied_without_downscale(self):
        src = encode(pattern_image((200, 100)), "JPEG")
        plain = make_variation({"width": 300})
        sharpened = make_variation({"width": 300, "sharpen": SHARPEN})
        assert render_bytes(StdImageFieldFile, src, sharpened) == render_bytes(
            StdImageFieldFile, src, plain
        )

    def test_sharpen_rgba_alpha_untouched(self):
        src = encode(pattern_image((600, 400), "RGBA"), "PNG")
        plain = make_variation({"width": 300, "format": "PNG"})
        sharpened = make_variation(
            {"width": 300, "format": "PNG", "sharpen": {"percent": 200}}
        )
        a, _ = StdImageFieldFile.process_variation(plain, Image.open(BytesIO(src)))
        b, _ = StdImageFieldFile.process_variation(sharpened, Image.open(BytesIO(src)))
        assert b.mode == "RGBA"
        assert a.getchannel("A").tobytes() == b.getchannel("A").tobytes()
        assert a.convert("RGB").tobytes() != b.convert("RGB").tobytes()

    @pytest.mark.parametrize("mode", ["P", "L", "LA", "CMYK", "1"])
    def test_sharpen_any_mode(self, mode):
        src_format = "JPEG" if mode in ("L", "CMYK") else "PNG"
        src = encode(pattern_image((300, 200), mode), src_format)
        for fmt in ("PNG", "WEBP"):
            variation = make_variation(
                {"width": 100, "format": fmt, "sharpen": SHARPEN}
            )
            assert opened(render_bytes(StdImageFieldFile, src, variation)).width == 100

    @pytest.mark.parametrize(
        "value",
        [
            True,
            [0.6, 60, 2],
            {"radius": 1, "sigma": 2},
            {"radius": True},
            {"percent": 60.5},
            {"threshold": "2"},
            {"radius": "1"},
        ],
    )
    def test_sharpen_validation(self, value):
        with pytest.raises(ValueError, match="sharpen"):
            make_variation({"width": 100, "sharpen": value})

    def test_sharpen_accepts_partial_and_none(self):
        assert make_variation({"width": 1, "sharpen": {}})["sharpen"] == {}
        assert make_variation({"width": 1, "sharpen": {"radius": 2}})["sharpen"] == {
            "radius": 2
        }
        assert "sharpen" not in make_variation({"width": 1, "sharpen": None})
