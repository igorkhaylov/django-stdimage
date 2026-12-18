import hashlib
import os
import re
import sys
import time
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import CommandError, call_command
from django.db import DatabaseError
from PIL import Image

from stdimage import StdImageField
from stdimage.management.commands import rendervariations as command
from stdimage.models import StdImageFieldFile
from tests.models import (
    CustomRenderVariationsModel,
    FormatsModel,
    JPEGModel,
    MyStorageModel,
    PruneModel,
    PruneNeighbourModel,
    ResizeModel,
    ThumbnailModel,
)
from tests.storage import MyFileSystemStorage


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

    @pytest.mark.parametrize("workers", [1, 2])
    def test_render_variations_callable_keeps_field_class(
        self, image_upload_file, clean_media, monkeypatch, workers
    ):
        obj = JPEGModel.objects.create(image=image_upload_file)
        expected = sorted(os.listdir(os.path.join(clean_media, "img")))
        assert expected == ["image.full.jpeg", "image.jpg", "image.thumbnail.jpeg"]
        obj.image.delete_variations()
        calls = []

        def render_variations(**kwargs):
            calls.append(kwargs)
            return True  # let the built-in render run as well

        field = JPEGModel._meta.get_field("image")
        monkeypatch.setattr(field, "render_variations", render_variations)
        call_command("rendervariations", "tests.JPEGModel.image", workers=workers)
        assert sorted(os.listdir(os.path.join(clean_media, "img"))) == expected
        with open(obj.image.thumbnail.path, "rb") as f:
            assert Image.open(f).format == "JPEG"
        assert [sorted(kwargs) for kwargs in calls] == [
            ["file_name", "replace", "storage", "variations"]
        ]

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

    @pytest.mark.parametrize("replace", [False, True])
    def test_workers_rows_sharing_a_file(self, image_upload_file, clean_media, replace):
        first = ResizeModel.objects.create(image=image_upload_file)
        expected = sorted(os.listdir(os.path.join(clean_media, "img")))
        assert len(expected) == 3  # original, medium, thumbnail
        for _ in range(11):
            ResizeModel.objects.create(image=first.image.name)
        if not replace:
            first.image.delete_variations()
        call_command(
            "rendervariations", "tests.ResizeModel.image", workers=4, replace=replace
        )
        assert sorted(os.listdir(os.path.join(clean_media, "img"))) == expected

    def test_workers_render_each_file_once(
        self, image_upload_file, render_spy, no_progressbar
    ):
        first = ResizeModel.objects.create(image=image_upload_file)
        for _ in range(5):
            ResizeModel.objects.create(image=first.image.name)
        second = ResizeModel.objects.create(image=image_upload_file)
        ResizeModel.objects.create(image=first.image.name)
        render_spy.clear()
        out = StringIO()
        call_command(
            "rendervariations", "tests.ResizeModel.image", workers=4, stdout=out
        )
        assert sorted(name for name, _ in render_spy) == sorted(
            [first.image.name] * 2 + [second.image.name] * 2
        )
        assert out.getvalue().splitlines() == [
            f"Processing: {first.image.name}",
            f"Processing: {second.image.name}",
        ]

    def test_workers_progressbar_counts_rendered_files(
        self, image_upload_file, monkeypatch
    ):
        progressbar = pytest.importorskip("progressbar")

        bars = []

        class SpyBar(progressbar.ProgressBar):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                bars.append(self)

        monkeypatch.setattr(progressbar, "ProgressBar", SpyBar)
        first = ThumbnailModel.objects.create(image=image_upload_file)
        for _ in range(7):
            ThumbnailModel.objects.create(image=first.image.name)
        ThumbnailModel.objects.create(image=image_upload_file)
        call_command(
            "rendervariations",
            "tests.ThumbnailModel.image",
            workers=3,
            stdout=StringIO(),
        )
        call_command(
            "rendervariations", "tests.ThumbnailModel.image", stdout=StringIO()
        )
        assert [(bar.max_value, bar.value) for bar in bars] == [(2, 2), (9, 9)]

    def test_one_worker_keeps_one_line_per_row(
        self, image_upload_file, render_spy, no_progressbar
    ):
        # The v1.2.0 path: every row is processed, also rows sharing a file.
        first = ResizeModel.objects.create(image=image_upload_file)
        for _ in range(2):
            ResizeModel.objects.create(image=first.image.name)
        render_spy.clear()
        out = StringIO()
        call_command("rendervariations", "tests.ResizeModel.image", stdout=out)
        assert len(render_spy) == 3 * 2
        assert out.getvalue().splitlines() == [f"Processing: {first.image.name}"] * 3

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


PRUNE_FILES = {
    "a.jpg": 100,
    "a.thumbnail.webp": 10,
    "a.small.webp": 20,
    "a.small.avif": 30,
    "a.large.webp": 40,
    "a.old.webp": 50,
    "a.2023.png": 60,
    "b.small.webp": 70,
}


@pytest.fixture
def prune_setup(clean_media, monkeypatch):
    """Files of PruneModel ``prune/a.jpg``; ``small`` switched to AVIF."""
    directory = os.path.join(clean_media, "prune")
    os.makedirs(directory)
    for name, size in PRUNE_FILES.items():
        with open(os.path.join(directory, name), "wb") as f:
            f.write(b"x" * size)
    PruneModel.objects.create(image="prune/a.jpg", other="prune/a.jpg")
    # Hidden by the default manager: protection must read _base_manager.
    PruneNeighbourModel._base_manager.create(picture="prune/a.2023.png")
    field = PruneModel._meta.get_field("image")
    monkeypatch.setattr(
        field,
        "variations",
        StdImageField(
            variations={"small": {"width": 400, "format": "AVIF"}}
        ).variations,
    )
    return directory


@pytest.mark.django_db
class TestPrune:
    def test_prune(self, prune_setup):
        out = StringIO()
        call_command(
            "rendervariations", "tests.PruneModel.image", "--prune", stdout=out
        )
        assert sorted(os.listdir(prune_setup)) == [
            "a.2023.png",
            "a.jpg",
            "a.large.webp",
            "a.small.avif",
            "b.small.webp",
        ]
        assert out.getvalue().splitlines() == [
            "tests.PruneModel.image: 3 file(s), 80 byte(s)",
            "Deleted 3 file(s), 80 byte(s).",
        ]

    def test_prune_verbose(self, prune_setup):
        out = StringIO()
        call_command(
            "rendervariations",
            "tests.PruneModel.image",
            "--prune",
            verbosity=2,
            stdout=out,
        )
        assert out.getvalue().splitlines()[:3] == [
            "Deleted: prune/a.old.webp",
            "Deleted: prune/a.small.webp",
            "Deleted: prune/a.thumbnail.webp",
        ]

    def test_prune_dry_run(self, prune_setup):
        out = StringIO()
        call_command(
            "rendervariations",
            "tests.PruneModel.image",
            "--prune",
            "--dry-run",
            "-i",
            "--workers",
            "4",
            stdout=out,
        )
        assert sorted(os.listdir(prune_setup)) == sorted(PRUNE_FILES)
        assert out.getvalue().splitlines() == [
            "Would delete: prune/a.old.webp (50 bytes)",
            "Would delete: prune/a.small.webp (20 bytes)",
            "Would delete: prune/a.thumbnail.webp (10 bytes)",
            "tests.PruneModel.image: 3 file(s), 80 byte(s)",
            "Would delete 3 file(s), 80 byte(s).",
        ]

    def test_prune_both_fields_of_the_same_file(self, prune_setup):
        out = StringIO()
        call_command(
            "rendervariations",
            "tests.PruneModel.image",
            "tests.PruneModel.other",
            "--prune",
            "--dry-run",
            stdout=out,
        )
        # a.large.webp is expected by ``other``, a.small.avif by ``image``; each
        # candidate is reported once.
        assert out.getvalue().splitlines() == [
            "Would delete: prune/a.old.webp (50 bytes)",
            "Would delete: prune/a.small.webp (20 bytes)",
            "Would delete: prune/a.thumbnail.webp (10 bytes)",
            "tests.PruneModel.image: 3 file(s), 80 byte(s)",
            "tests.PruneModel.other: 0 file(s), 0 byte(s)",
            "Would delete 3 file(s), 80 byte(s).",
        ]

    def test_prune_keeps_originals_of_any_row(self, prune_setup):
        # A row of the same field whose original looks like a variation of a.jpg.
        PruneModel.objects.create(image="prune/a.old.webp")
        call_command("rendervariations", "tests.PruneModel.image", "--prune")
        assert "a.old.webp" in os.listdir(prune_setup)
        assert "a.thumbnail.webp" not in os.listdir(prune_setup)

    def test_prune_lists_each_directory_once(self, prune_setup, monkeypatch):
        PruneModel.objects.create(image="prune/b.jpg")
        PruneModel.objects.create(image="prune/c.jpg")
        PruneModel.objects.create(image="other/d.jpg")
        calls = []
        listdir = MyFileSystemStorage.listdir

        def spy(self, path):
            calls.append(path)
            return listdir(self, path)

        monkeypatch.setattr(MyFileSystemStorage, "listdir", spy)
        call_command("rendervariations", "tests.PruneModel.image", "--prune")
        assert calls == ["other", "prune"]
        # b.small.webp belongs to b.jpg now and small is AVIF.
        assert "b.small.webp" not in os.listdir(prune_setup)

    @pytest.mark.parametrize(
        "routes",
        [
            ["tests.PruneModel.other", "tests.PruneModel.image"],
            ["tests.PruneModel.image"],
        ],
    )
    def test_prune_keeps_rows_saved_during_the_run(
        self, prune_setup, monkeypatch, routes
    ):
        # An editor uploads an image while prune lists and deletes files: the new
        # row and its freshly rendered variations must survive.
        fresh = ["fresh.jpg", "fresh.small.avif", "fresh.gone.webp"]
        listdir = MyFileSystemStorage.listdir

        def upload_then_list(self, path):
            if not PruneModel.objects.filter(image="prune/fresh.jpg").exists():
                for name in fresh:
                    with open(os.path.join(prune_setup, name), "wb") as f:
                        f.write(b"x")
                PruneModel.objects.create(image="prune/fresh.jpg")
            return listdir(self, path)

        monkeypatch.setattr(MyFileSystemStorage, "listdir", upload_then_list)
        call_command("rendervariations", *routes, "--prune")
        assert set(fresh) <= set(os.listdir(prune_setup))
        assert "a.thumbnail.webp" not in os.listdir(prune_setup)

    def test_prune_reads_the_database_before_listing(self, prune_setup, monkeypatch):
        events = []
        listdir = MyFileSystemStorage.listdir
        original_names = command._original_names

        def spy_names(model, attname):
            events.append("db")
            return original_names(model, attname)

        def spy_listdir(self, path):
            events.append("listdir")
            return listdir(self, path)

        monkeypatch.setattr(command, "_original_names", spy_names)
        monkeypatch.setattr(MyFileSystemStorage, "listdir", spy_listdir)
        call_command(
            "rendervariations",
            "tests.PruneModel.other",
            "tests.PruneModel.image",
            "--prune",
        )
        first_listdir = events.index("listdir")
        assert "db" not in events[first_listdir:]

    def test_prune_ignores_missing_directory(self, clean_media):
        PruneModel.objects.create(image="gone/x.jpg")
        out = StringIO()
        call_command(
            "rendervariations", "tests.PruneModel.image", "--prune", stdout=out
        )
        assert out.getvalue().splitlines()[-1] == "Deleted 0 file(s), 0 byte(s)."

    def test_prune_root_directory(self, clean_media):
        for name in ("r.jpg", "r.thumbnail.webp", "r.gone.webp"):
            with open(os.path.join(clean_media, name), "wb") as f:
                f.write(b"x")
        PruneModel.objects.create(image="r.jpg")
        call_command("rendervariations", "tests.PruneModel.image", "--prune")
        assert sorted(os.listdir(clean_media)) == ["r.jpg", "r.thumbnail.webp"]

    @pytest.mark.parametrize("broken_model", [PruneNeighbourModel, PruneModel])
    def test_prune_database_error_deletes_nothing(
        self, prune_setup, monkeypatch, broken_model
    ):
        def broken(model, attname):
            if model is broken_model:
                raise DatabaseError("no such table")
            return original_names(model, attname)

        original_names = command._original_names
        monkeypatch.setattr(command, "_original_names", broken)
        with pytest.raises(CommandError, match="nothing was deleted"):
            call_command("rendervariations", "tests.PruneModel.image", "--prune")
        assert sorted(os.listdir(prune_setup)) == sorted(PRUNE_FILES)

    def test_dry_run_without_prune_raises(self):
        with pytest.raises(CommandError, match="--dry-run can only be used"):
            call_command("rendervariations", "tests.PruneModel.image", "--dry-run")

    @pytest.mark.parametrize("flags", [["--replace"], ["--only", "small"]])
    def test_prune_with_only_or_replace_raises(self, flags):
        with pytest.raises(CommandError, match="cannot be combined"):
            call_command(
                "rendervariations", "tests.PruneModel.image", "--prune", *flags
            )

    def test_prune_needs_stdimage_field(self):
        with pytest.raises(CommandError, match="is not a StdImageField"):
            call_command(
                "rendervariations", "tests.PruneNeighbourModel.picture", "--prune"
            )


def test_readme_async_example_accepts_command_arguments():
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
    source = re.search(
        r"^def image_processor\(.*?^    return False.*?$", readme, re.M | re.S
    )[0]
    queued = []
    namespace = {
        "process_photo_image": SimpleNamespace(delay=lambda *a: queued.append(a))
    }
    exec(source, namespace)  # nosec B102 - code from the project's own README
    image_processor = namespace["image_processor"]
    # On save (StdImageFieldFile.save) and from rendervariations:
    assert image_processor(file_name="a.jpg", variations={}, storage=None) is False
    assert (
        image_processor(file_name="a.jpg", variations={}, replace=False, storage=None)
        is False
    )
    assert len(queued) == 2
