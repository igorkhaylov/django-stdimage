import os
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from django.apps import apps
from django.core.management import BaseCommand, CommandError
from django.db import connections

from stdimage.models import StdImageField, get_variation_format
from stdimage.utils import render_variations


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

    def handle(self, *args, **options):
        replace = options["replace"]
        ignore_missing = options["ignore_missing"]
        routes = options["field_path"]
        only = _parse_only(options.get("only"))
        workers = options.get("workers", 1)
        if workers is None or workers < 1:
            raise CommandError("--workers must be a positive integer.")

        resolved = map(self._resolve_route, routes)
        if only is not None:
            # Validate every route before rendering anything.
            resolved = list(resolved)
            for route, _model_class, _field_name, field in resolved:
                _check_std_image_field(route, field)
                unknown = set(only) - set(field.variations)
                if unknown:
                    raise CommandError(
                        f"Unknown variation(s) {sorted(unknown)} for {route}. "
                        f"Available: {sorted(field.variations)}"
                    )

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
            kwargs.pop("field_class")
            do_render = do_render(**kwargs)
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
