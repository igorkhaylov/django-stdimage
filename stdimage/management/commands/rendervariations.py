import os
import re
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor

from django.apps import apps
from django.core.management import BaseCommand, CommandError
from django.db import DatabaseError, connections
from django.db.models import FileField

from stdimage.models import VARIATION_EXTENSIONS, StdImageField, get_variation_format
from stdimage.utils import render_variations

# ``{base}.{variation}.{ext}``: what get_variation_name produces. ``[\w-]+`` has no
# dots, so ``photo.2023.small.webp`` is never read as a variation of ``photo.jpg``.
VARIATION_FILE_RE = re.compile(
    r"^(?P<base>.+)\.(?P<name>[\w-]+)\.(?P<ext>%s)$"
    % "|".join(sorted(VARIATION_EXTENSIONS))
)


class Command(BaseCommand):
    help = "Renders all variations of a StdImageField."

    def add_arguments(self, parser):
        parser.add_argument(
            "field_path", nargs="+", type=str, help="<app.model.field app.model.field>"
        )
        parser.add_argument(
            "--replace",
            action="store_true",
            dest="replace",
            default=False,
            help="Replace existing files.",
        )

        parser.add_argument(
            "-i",
            "--ignore-missing",
            action="store_true",
            dest="ignore_missing",
            default=False,
            help="Ignore missing source file error and skip render for that file",
        )
        parser.add_argument(
            "--only",
            dest="only",
            default=None,
            help=(
                "Comma-separated variation names to render (e.g. small,card); "
                "the other variations are left alone."
            ),
        )
        parser.add_argument(
            "--workers",
            dest="workers",
            type=int,
            default=1,
            help="Number of threads that render images in parallel (default: 1).",
        )
        parser.add_argument(
            "--prune",
            action="store_true",
            dest="prune",
            default=False,
            help=(
                "Delete variation files the field no longer defines (old names or "
                "extensions) instead of rendering. Files referenced by any "
                "FileField and files expected by any StdImageField are kept."
            ),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            dest="dry_run",
            default=False,
            help="With --prune: list what would be deleted, delete nothing.",
        )

    def handle(self, *args, **options):
        replace = options["replace"]
        ignore_missing = options["ignore_missing"]
        routes = options["field_path"]
        prune = options.get("prune", False)
        dry_run = options.get("dry_run", False)
        workers = options.get("workers", 1)
        self.verbosity = options.get("verbosity", 1)
        if dry_run and not prune:
            raise CommandError("--dry-run can only be used together with --prune.")
        if workers is None or workers < 1:
            raise CommandError("--workers must be a positive integer.")
        if prune and (replace or options.get("only") is not None):
            raise CommandError("--prune cannot be combined with --replace or --only.")
        only = _parse_only(options.get("only"))

        resolved = map(self._resolve_route, routes)
        if prune or only is not None:
            # Validate every route before doing any work.
            resolved = list(resolved)
            for route, _model_class, _field_name, field in resolved:
                _check_std_image_field(route, field)
                unknown = set(only or ()) - set(field.variations)
                if unknown:
                    raise CommandError(
                        f"Unknown variation(s) {sorted(unknown)} for {route}. "
                        f"Available: {sorted(field.variations)}"
                    )
        if prune:
            self.prune(resolved, dry_run)
            return

        for route, model_class, field_name, field in resolved:
            queryset = model_class._default_manager.exclude(
                **{f"{field_name}__isnull": True}
            ).exclude(**{field_name: ""})
            obj = queryset.first()
            do_render = True
            if obj:
                f = getattr(obj, field_name)
                do_render = f.field.render_variations
            count = queryset.count()
            images = queryset.values_list(field_name, flat=True).iterator()
            if workers > 1:
                # Rows that share an original must not render the same files in
                # two threads at once: on a storage that does not overwrite, the
                # second save would land under a new name (``a.small_XXXX.webp``).
                count = queryset.order_by().values(field_name).distinct().count()
                images = _unique(images)

            extra = {}
            if only is not None or workers > 1:
                variations = field.variations
                if only is not None:
                    variations = {name: variations[name] for name in only}
                if workers > 1:
                    variations = _limit_avif_threads(variations, workers)
                extra = {"variations": variations, "workers": workers}
            self.render(
                field, images, count, replace, ignore_missing, do_render, **extra
            )

    def _resolve_route(self, route):
        try:
            app_label, model_name, field_name = route.rsplit(".", 2)
        except ValueError:
            raise CommandError(
                f"Error parsing field_path '{route}'. Use format "
                "<app.model.field app.model.field>."
            )
        model_class = apps.get_model(app_label, model_name)
        field = model_class._meta.get_field(field_name)
        return route, model_class, field_name, field

    def prune(self, fields, dry_run):
        """Delete variation files that the selected fields no longer define."""
        # Every database read happens before the first listdir or delete: a
        # database error aborts the command while nothing has been removed yet, and
        # a row saved while the files are being deleted can neither be missing from
        # ``protected`` nor have its new files listed as candidates. The originals
        # are read before ``protected``, so every original that is still referenced
        # once ``protected`` is built is protected along with its variations.
        originals = [
            (route, field, _originals_by_dir(model_class, field))
            for route, model_class, _field_name, field in fields
        ]
        protected = _collect_protected_names()
        handled = set()
        total_files = total_bytes = 0
        for route, field, by_dir in originals:
            field_files = field_bytes = 0
            for path in _prune_candidates(field, by_dir, protected):
                if path in handled:  # the same file seen through another route
                    continue
                handled.add(path)
                try:
                    size = field.storage.size(path)
                except FileNotFoundError:
                    size = 0
                if dry_run:
                    self.stdout.write(f"Would delete: {path} ({size} bytes)")
                else:
                    field.storage.delete(path)
                    if self.verbosity >= 2:
                        self.stdout.write(f"Deleted: {path}")
                field_files += 1
                field_bytes += size
            self.stdout.write(f"{route}: {field_files} file(s), {field_bytes} byte(s)")
            total_files += field_files
            total_bytes += field_bytes
        verb = "Would delete" if dry_run else "Deleted"
        self.stdout.write(
            f"{verb} {total_files} file(s), {total_bytes} byte(s).",
            self.style.SUCCESS,
        )

    def render(
        self,
        field,
        images,
        count,
        replace,
        ignore_missing,
        do_render,
        *,
        variations=None,
        workers=1,
    ):
        if variations is None:
            variations = field.variations
        kwargs_list = (
            dict(
                file_name=file_name,
                do_render=do_render,
                variations=variations,
                replace=replace,
                storage=field.storage,
                field_class=field.attr_class,
                ignore_missing=ignore_missing,
            )
            for file_name in images
        )
        try:
            import progressbar
        except ImportError:
            for file_name in _iter_results(kwargs_list, workers):
                self.stdout.write(f"Processing: {file_name}", self.style.NOTICE)
        else:
            with progressbar.ProgressBar(
                max_value=count,
                widgets=(
                    progressbar.RotatingMarker(),
                    " | ",
                    progressbar.AdaptiveETA(),
                    " | ",
                    progressbar.Percentage(),
                    " ",
                    progressbar.Bar(),
                ),
            ) as bar:
                for _ in _iter_results(kwargs_list, workers):
                    bar += 1


def render_field_variations(kwargs):
    ignore_missing = kwargs.pop("ignore_missing")
    do_render = kwargs.pop("do_render")
    try:
        if callable(do_render):
            # The callable gets the v1.2.0 arguments (file_name, variations, replace,
            # storage); the render below still uses the field's own file class.
            do_render = do_render(
                **{key: value for key, value in kwargs.items() if key != "field_class"}
            )
        if do_render:
            render_variations(**kwargs)
    except FileNotFoundError as e:
        if not ignore_missing:
            raise CommandError(
                "Source file was not found, terminating. "
                "Use -i/--ignore-missing to skip this error."
            ) from e
    return kwargs["file_name"]


def _render_in_thread(kwargs):
    try:
        return render_field_variations(kwargs)
    finally:
        # A worker thread may have opened its own database connections (e.g. in a
        # render_variations callable); they are not reused after the thread ends.
        connections.close_all()


def _iter_results(kwargs_list, workers):
    """Render every item and yield the file names in submission order.

    With one worker this is a plain ``map``. With more, items go to a thread pool
    with at most ``2 * workers`` of them in flight, so the database iterator is
    consumed (in the calling thread) only as fast as images are rendered.
    """
    if workers <= 1:
        yield from map(render_field_variations, kwargs_list)
        return
    with ThreadPoolExecutor(max_workers=workers) as executor:
        pending = deque()
        try:
            for kwargs in kwargs_list:
                pending.append(executor.submit(_render_in_thread, kwargs))
                if len(pending) >= workers * 2:
                    yield pending.popleft().result()
            while pending:
                yield pending.popleft().result()
        finally:
            for future in pending:
                future.cancel()


def _unique(names):
    """Yield every name once, in the order of first appearance."""
    seen = set()
    for name in names:
        if name not in seen:
            seen.add(name)
            yield name


def _available_cpus():
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:  # not available on macOS and Windows
        return os.cpu_count() or 1


def _limit_avif_threads(variations, workers):
    """Return the variations with a ``max_threads`` that fits ``workers`` threads.

    The AVIF encoder uses one thread per CPU by default; with several workers that
    oversubscribes the CPUs. An explicit ``max_threads`` is kept. Returns a new
    dict and never mutates the variations or their ``kwargs``, which are shared
    between fields.
    """
    max_threads = max(1, _available_cpus() // workers)
    limited = {}
    for name, variation in variations.items():
        kwargs = variation.get("kwargs") or {}
        is_avif = (
            get_variation_format(variation) == "AVIF"
            or str(kwargs.get("format", "")).upper() == "AVIF"
        )
        if is_avif and "max_threads" not in kwargs:
            variation = {**variation, "kwargs": {**kwargs, "max_threads": max_threads}}
        limited[name] = variation
    return limited


def _parse_only(value):
    if value is None:
        return None
    names = list(dict.fromkeys(n.strip() for n in value.split(",") if n.strip()))
    if not names:
        raise CommandError("--only needs at least one variation name.")
    return names


def _check_std_image_field(route, field):
    if not isinstance(field, StdImageField):
        raise CommandError(f"{route} is not a StdImageField.")


def _original_names(model, attname):
    """Return the distinct non-empty values of a file field, soft-deleted rows too."""
    return (
        model._base_manager.exclude(**{f"{attname}__isnull": True})
        .exclude(**{attname: ""})
        .values_list(attname, flat=True)
        .distinct()
        .iterator()
    )


def _collect_protected_names():
    """Return every file name that prune must keep.

    That is the value of every ``FileField`` (and subclasses) of every installed
    model, plus every variation file that a ``StdImageField`` expects for its
    values. A file referenced by several fields is protected by all of them.
    """
    protected = set()
    for model in apps.get_models():
        if model._meta.proxy:
            continue
        for field in model._meta.concrete_fields:
            if not isinstance(field, FileField):
                continue
            try:
                for name in _original_names(model, field.attname):
                    protected.add(name)
                    if isinstance(field, StdImageField):
                        protected.update(
                            field.attr_class.get_variation_file_name(name, variation)
                            for variation in field.variations.values()
                        )
            except DatabaseError as e:
                raise CommandError(
                    f"Cannot read {model._meta.label}.{field.name} ({e}); nothing "
                    "was deleted. Prune needs every file field of every installed "
                    "model to be readable."
                ) from e
    return protected


def _originals_by_dir(model, field):
    """Return ``{directory: {base names}}`` of the field's originals."""
    by_dir = defaultdict(set)
    try:
        for name in _original_names(model, field.attname):
            directory, file_name = os.path.split(name)
            by_dir[directory].add(os.path.splitext(file_name)[0])
    except DatabaseError as e:
        raise CommandError(
            f"Cannot read {model._meta.label}.{field.name} ({e}); nothing was deleted."
        ) from e
    return by_dir


def _prune_candidates(field, by_dir, protected):
    """Yield the variation files of the field's originals that are not protected.

    ``by_dir`` comes from ``_originals_by_dir``. Every directory that holds an
    original is listed once.
    """
    for directory in sorted(by_dir):
        bases = by_dir[directory]
        try:
            _dirs, files = field.storage.listdir(directory)
        except FileNotFoundError:
            continue
        for file_name in sorted(files):
            match = VARIATION_FILE_RE.match(file_name)
            if not match or match["base"] not in bases:
                continue
            path = os.path.join(directory, file_name)
            if path not in protected:
                yield path
