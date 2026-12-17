import hashlib
import os
import sys
import time
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from stdimage import StdImageField
from stdimage.management.commands import rendervariations as command
from stdimage.models import StdImageFieldFile
from tests.models import (
    CustomRenderVariationsModel,
    FormatsModel,
    MyStorageModel,
    ResizeModel,
    ThumbnailModel,
)


def _read(path):
    with open(path, "rb") as f:
        return f.read()


@pytest.fixture
def no_progressbar(monkeypatch):
    """Make ``import progressbar`` fail, so the command prints file names."""
    monkeypatch.setitem(sys.modules, "progressbar", None)


@pytest.fixture
def render_spy(monkeypatch):
    """Record the variations passed to render_variation instead of rendering."""
    calls = []

    def fake(cls, file_name, variation, replace=True, storage=None):
        calls.append((file_name, variation))
        return cls.get_variation_file_name(file_name, variation)

    monkeypatch.setattr(StdImageFieldFile, "render_variation", classmethod(fake))
    return calls


@pytest.mark.django_db
class TestRenderVariations:
    def test_no_options(self, image_upload_file):
        obj = ThumbnailModel.objects.create(image=image_upload_file)
        file_path = obj.image.thumbnail.path
        obj.image.delete_variations()
        call_command("rendervariations", "tests.ThumbnailModel.image")
        assert os.path.exists(file_path)

    def test_no_replace(self, image_upload_file):
        obj = ThumbnailModel.objects.create(image=image_upload_file)
        file_path = obj.image.thumbnail.path
        assert os.path.exists(file_path)
        before = os.path.getmtime(file_path)
        time.sleep(0.1)
        call_command(
            "rendervariations",
            "tests.ThumbnailModel.image",
        )
        assert os.path.exists(file_path)
        after = os.path.getmtime(file_path)
        assert before == after

    def test_replace(self, image_upload_file):
        obj = ThumbnailModel.objects.create(image=image_upload_file)
        file_path = obj.image.thumbnail.path
        assert os.path.exists(file_path)
        before = os.path.getmtime(file_path)
        time.sleep(0.1)
        call_command("rendervariations", "tests.ThumbnailModel.image", replace=True)
        assert os.path.exists(file_path)
        after = os.path.getmtime(file_path)
        assert before != after

    def test_ignore_missing(self, image_upload_file):
        obj = ThumbnailModel.objects.create(image=image_upload_file)
        file_path = obj.image.path
        assert os.path.exists(file_path)
        os.remove(file_path)
        assert not os.path.exists(file_path)
        time.sleep(0.1)
        call_command(
            "rendervariations",
            "tests.ThumbnailModel.image",
            "--ignore-missing",
            replace=True,
        )

    def test_short_ignore_missing(self, image_upload_file):
        obj = ThumbnailModel.objects.create(image=image_upload_file)
        file_path = obj.image.path
        assert os.path.exists(file_path)
        os.remove(file_path)
        assert not os.path.exists(file_path)
        time.sleep(0.1)
        call_command(
            "rendervariations",
            "tests.ThumbnailModel.image",
            "-i",
            replace=True,
        )

    def test_no_ignore_missing(self, image_upload_file):
        obj = ThumbnailModel.objects.create(image=image_upload_file)
        file_path = obj.image.path
        assert os.path.exists(file_path)
        os.remove(file_path)
        assert not os.path.exists(file_path)
        time.sleep(0.1)
        with pytest.raises(CommandError):
            call_command(
                "rendervariations",
                "tests.ThumbnailModel.image",
                replace=True,
            )

    def test_none_default_storage(self, image_upload_file):
        obj = MyStorageModel.customer_manager.create(image=image_upload_file)
        file_path = obj.image.thumbnail.path
        obj.image.delete_variations()
        call_command("rendervariations", "tests.MyStorageModel.image")
        assert os.path.exists(file_path)

    def test_invalid_field_path(self):
        with pytest.raises(CommandError) as exc_info:
            call_command("rendervariations", "MyStorageModel.image")

        error_message = (
            "Error parsing field_path 'MyStorageModel.image'. "
            "Use format <app.model.field app.model.field>."
        )
        assert str(exc_info.value) == error_message

    def test_custom_render_variations(self, image_upload_file):
        obj = CustomRenderVariationsModel.objects.create(image=image_upload_file)
        file_path = obj.image.thumbnail.path
        assert os.path.exists(file_path)
        with open(file_path, "rb") as f:
            before = hashlib.md5(f.read()).hexdigest()
        call_command(
            "rendervariations",
            "tests.CustomRenderVariationsModel.image",
            replace=True,
        )
        assert os.path.exists(file_path)
        with open(file_path, "rb") as f:
            after = hashlib.md5(f.read()).hexdigest()
        assert before == after

    def test_output_without_progressbar(self, image_upload_file, no_progressbar):
        objs = [
            ThumbnailModel.objects.create(image=image_upload_file) for _ in range(3)
        ]
        out = StringIO()
        call_command("rendervariations", "tests.ThumbnailModel.image", stdout=out)
        assert out.getvalue().splitlines() == [
            f"Processing: {obj.image.name}" for obj in objs
        ]


@pytest.mark.django_db
class TestOnly:
    def test_only_renders_listed(self, image_upload_file):
        obj = ResizeModel.objects.create(image=image_upload_file)
        medium, thumbnail = obj.image.medium.path, obj.image.thumbnail.path
        obj.image.delete_variations()
        call_command("rendervariations", "tests.ResizeModel.image", only="medium")
        assert os.path.exists(medium)
        assert not os.path.exists(thumbnail)

    def test_only_with_replace(self, image_upload_file):
        obj = ResizeModel.objects.create(image=image_upload_file)
        medium, thumbnail = obj.image.medium.path, obj.image.thumbnail.path
        before = os.path.getmtime(medium), os.path.getmtime(thumbnail)
        time.sleep(0.1)
        call_command(
            "rendervariations",
            "tests.ResizeModel.image",
            "--only",
            "medium",
            "--replace",
        )
        assert os.path.getmtime(medium) != before[0]
        assert os.path.getmtime(thumbnail) == before[1]

    def test_only_several_names(self, image_upload_file):
        obj = ResizeModel.objects.create(image=image_upload_file)
        medium, thumbnail = obj.image.medium.path, obj.image.thumbnail.path
        obj.image.delete_variations()
        call_command(
            "rendervariations", "tests.ResizeModel.image", only=" thumbnail, medium,"
        )
        assert os.path.exists(medium)
        assert os.path.exists(thumbnail)

    def test_only_unknown_raises(self, image_upload_file):
        ResizeModel.objects.create(image=image_upload_file)
        with pytest.raises(CommandError) as exc_info:
            call_command(
                "rendervariations", "tests.ResizeModel.image", only="medium,large"
            )
        assert str(exc_info.value) == (
            "Unknown variation(s) ['large'] for tests.ResizeModel.image. "
            "Available: ['medium', 'thumbnail']"
        )

    def test_only_checks_every_route_first(self, image_upload_file):
        obj = ResizeModel.objects.create(image=image_upload_file)
        medium = obj.image.medium.path
        obj.image.delete_variations()
        with pytest.raises(CommandError, match="ThumbnailModel"):
            call_command(
                "rendervariations",
                "tests.ResizeModel.image",
                "tests.ThumbnailModel.image",
                only="medium",
            )
        assert not os.path.exists(medium)

    @pytest.mark.parametrize("value", ["", ",", " , "])
    def test_only_empty_raises(self, value):
        with pytest.raises(CommandError, match="at least one variation"):
            call_command("rendervariations", "tests.ResizeModel.image", only=value)

    def test_only_needs_stdimage_field(self):
        with pytest.raises(CommandError, match="is not a StdImageField"):
            call_command("rendervariations", "tests.ResizeModel.id", only="medium")


@pytest.mark.django_db
class TestWorkers:
    def test_workers_same_files_as_one(self, image_upload_file, clean_media):
        objs = [ResizeModel.objects.create(image=image_upload_file) for _ in range(12)]

        def render(workers):
            for obj in objs:
                obj.image.delete_variations()
            call_command("rendervariations", "tests.ResizeModel.image", workers=workers)
            return {
                name: _read(os.path.join(clean_media, "img", name))
                for name in sorted(os.listdir(os.path.join(clean_media, "img")))
            }

        one, four = render(1), render(4)
        assert len(one) == 12 * 3  # original, medium, thumbnail
        assert one == four

    def test_workers_output_order(self, image_upload_file, no_progressbar):
        objs = [
            ThumbnailModel.objects.create(image=image_upload_file) for _ in range(9)
        ]
        out = StringIO()
        call_command(
            "rendervariations", "tests.ThumbnailModel.image", workers=3, stdout=out
        )
        assert out.getvalue().splitlines() == [
            f"Processing: {obj.image.name}" for obj in objs
        ]

    @pytest.mark.parametrize("workers", ["0", "-2"])
    def test_workers_invalid(self, workers):
        with pytest.raises(CommandError, match="--workers"):
            call_command(
                "rendervariations", "tests.ThumbnailModel.image", "--workers", workers
            )

    def test_workers_avif_max_threads(self, image_upload_file, monkeypatch, render_spy):
        monkeypatch.setattr(command, "_available_cpus", lambda: 8)
        field = FormatsModel._meta.get_field("image")
        variations = StdImageField(
            variations={
                **field._variations,
                "explicit": {
                    "width": 40,
                    "format": "AVIF",
                    "kwargs": {"max_threads": 3},
                },
            }
        ).variations
        with pytest.warns(DeprecationWarning):
            variations.update(
                StdImageField(
                    variations={"legacy": {"width": 40, "kwargs": {"format": "avif"}}}
                ).variations
            )
        monkeypatch.setattr(field, "variations", variations)
        monkeypatch.setattr(field, "render_variations", True)
        snapshot = {
            name: dict(v, kwargs=dict(v["kwargs"])) for name, v in variations.items()
        }
        FormatsModel.objects.create(image=image_upload_file)
        render_spy.clear()

        call_command("rendervariations", "tests.FormatsModel.image", workers=4)
        kwargs = {variation["name"]: variation["kwargs"] for _, variation in render_spy}
        assert kwargs["avif"] == {"max_threads": 2}
        assert kwargs["legacy"] == {"format": "avif", "max_threads": 2}
        assert kwargs["explicit"] == {"max_threads": 3}
        for name in ("plain", "webp", "jpeg", "png"):
            assert kwargs[name] == {}
        assert variations == snapshot  # field.variations is not mutated

        render_spy.clear()
        call_command("rendervariations", "tests.FormatsModel.image", workers=1)
        kwargs = {variation["name"]: variation["kwargs"] for _, variation in render_spy}
        assert kwargs["avif"] == {}
        assert kwargs["legacy"] == {"format": "avif"}

    def test_workers_max_threads_at_least_one(self, monkeypatch):
        monkeypatch.setattr(command, "_available_cpus", lambda: 2)
        variations = {"card": {"name": "card", "format": "AVIF", "kwargs": {}}}
        limited = command._limit_avif_threads(variations, 8)
        assert limited["card"]["kwargs"] == {"max_threads": 1}
        assert variations["card"]["kwargs"] == {}

    def test_available_cpus(self):
        assert command._available_cpus() >= 1

    def test_workers_missing_source_raises(self, image_upload_file):
        objs = [
            ThumbnailModel.objects.create(image=image_upload_file) for _ in range(6)
        ]
        os.remove(objs[3].image.path)
        with pytest.raises(CommandError, match="Source file was not found"):
            call_command(
                "rendervariations",
                "tests.ThumbnailModel.image",
                workers=3,
                replace=True,
            )

    def test_workers_ignore_missing(self, image_upload_file):
        objs = [
            ThumbnailModel.objects.create(image=image_upload_file) for _ in range(6)
        ]
        os.remove(objs[3].image.path)
        for obj in objs:
            obj.image.delete_variations()
        call_command("rendervariations", "tests.ThumbnailModel.image", "-i", workers=3)
        rendered = [os.path.exists(obj.image.thumbnail.path) for obj in objs]
        assert rendered == [True, True, True, False, True, True]

    def test_iter_results_keeps_a_bounded_window(self, monkeypatch):
        monkeypatch.setattr(
            command, "render_field_variations", lambda k: k["file_name"]
        )
        consumed = []

        def items():
            for i in range(100):
                consumed.append(i)
                yield {"file_name": str(i)}

        results = command._iter_results(items(), 2)
        assert next(results) == "0"
        assert len(consumed) <= 2 * 2 + 1
        assert list(results) == [str(i) for i in range(1, 100)]

    def test_iter_results_reraises(self, monkeypatch):
        def fail_on_three(kwargs):
            if kwargs["file_name"] == "3":
                raise CommandError("boom")
            return kwargs["file_name"]

        monkeypatch.setattr(command, "render_field_variations", fail_on_three)
        items = ({"file_name": str(i)} for i in range(50))
        with pytest.raises(CommandError, match="boom"):
            list(command._iter_results(items, 4))
