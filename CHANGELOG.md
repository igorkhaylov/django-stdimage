# Changelog

## v1.3.0

A minor release with no breaking changes. A project that updates the pin and changes
nothing else gets the same file names, formats, encoder options, variation sets and
API as with v1.2.0, and no new migrations. The only differences are the bug fixes
below; two of them change the pixels of **new** renders of some images (see
"Changes to new renders"). Requirements are unchanged: Python ≥ 3.10, Django ≥ 5.2,
Pillow ≥ 11.3. AVIF is optional.

**Package version.** The fork is tagged `v1.x.y`, the installed package keeps the
upstream numbering in `setup.cfg`: tags `v1.0.0`–`v1.2.0` install as
`django-stdimage 6.1.0`, tag `v1.3.0` installs as `django-stdimage 6.2.0`
(`pip show django-stdimage`). Because the version now grows, `pip install -U
git+...@v1.3.0` over v1.2.0 really replaces the code; lock files show `6.2.0`.

### New features

- **Output format per variation.** The optional top-level `format` key (`WEBP`, `AVIF`,
  `JPEG`, `PNG`, case insensitive) sets the encoder, its default options and the file
  extension (`a.card.avif`). `AVIF` defaults to `quality=60, speed=6`; `JPEG` flattens
  transparency onto white; `PNG` keeps the source mode. The variation's `kwargs` still
  win over the defaults. Variations without `format` behave exactly as before.
- **System check `stdimage.E001`.** `manage.py check` reports variations whose explicit
  `format` needs a codec that this Pillow build lacks (e.g. no libavif). Variations
  without `format` are never checked.
- **`sharpen` variation option.** `{"radius": 0.6, "percent": 60, "threshold": 2}`
  applies an unsharp mask after downscaling; alpha is not sharpened.
- **`rendervariations --only small,card`** renders (with `--replace`: re-renders) only
  the listed variations.
- **`rendervariations --workers N`** renders in `N` threads. AVIF variations without an
  explicit `max_threads` get `max(1, CPUs // N)` encoder threads. Rows that share an
  original render it once (no `a.small_XXXX.webp` duplicates on storages that do not
  overwrite); the progress counts distinct files. With one worker (the default) every
  row is processed as before.
- **`rendervariations --prune [--dry-run]`** deletes variation files the field no longer
  defines (removed variations, old extensions). It never deletes a file referenced by
  any `FileField` of any installed model or a variation expected by any
  `StdImageField`, reads rows through `_base_manager`, reads the database in full
  (originals of the selected fields, then the protection list) before listing or
  deleting anything, and lists each directory once. Rows saved while it runs are left
  alone.
- **Variations are no longer written into migrations.** `StdImageField.deconstruct()`
  no longer returns `variations`, so changing `STDIMAGE_DEFAULT_VARIATIONS` or a
  field's variations needs no `AlterField`. Old migrations with `variations=` still
  load, and `Field.clone()` keeps the field's variations. A subclass that overrides
  `deconstruct()` still receives `variations` from `super().deconstruct()` exactly as
  with v1.2.0, so overrides that remove them (`del kwargs["variations"]`, the Django
  docs pattern for arguments fixed in `__init__`) keep working, and overrides that
  leave them in keep writing them into migrations as before (pop them to stop that).
- **The source is read once per `render_variations`**, both
  `StdImageFieldFile.render_variations()` and `stdimage.utils.render_variations()`:
  on S3 this is one GET per image instead of one per variation. Nothing is read when
  every variation already exists and is skipped.
- New setting **`STDIMAGE_CONVERT_TO_SRGB`** (default `True`), see below.

### Fixes

- EXIF orientation is applied **before** resizing, so `width`, `height` and `crop`
  apply to the image as displayed. A portrait phone photo 4000×3000 with
  Orientation 6 and `width=400` was rendered 300×400; it is now 400×533. Rotated JPEGs
  still use draft (DCT) scaling.
- ICC-profiled sources are converted to sRGB and the profile is not embedded in the
  variation. WebP dropped the profile while AVIF kept it, so the same image showed
  different colours per format.
- `delete_variations()` on an empty field no longer raises `TypeError` (this broke
  `post_delete` with `delete_orphans=True` on a row without an image).
- `force_min_size=True` no longer raises `TypeError` with width-only variations (the
  built-in set included). A missing width or height does not constrain that axis.
- `rendervariations` on a field with a `render_variations` callable that returns
  `True` rendered with `StdImageFieldFile` instead of the field's file class, so a
  `JPEGField` (or a subclass with its own names) got `.webp` WebP files there. The
  callable still receives `file_name`, `variations`, `replace` and `storage`.
- `StdImageField` docstrings describe the real `render_variations` callable arguments,
  `force_min_size` and the variation keys.
- Tests: settings use `STORAGES` (Django 5.1 removed `DEFAULT_FILE_STORAGE`); the
  obsolete multiprocessing test was replaced by real `--workers` tests; one CI cell
  now fails if Pillow lacks AVIF, so the AVIF tests really run.

### Changes to new renders

Existing files are not touched until they are re-rendered. Everything not listed here
is byte-identical to v1.2.0 (the test suite compares against a frozen copy of the
v1.2.0 code).

- **Rotated or mirrored photos (EXIF orientation 2–8)** get the correct size and
  crop, which differs from what v1.2.0 rendered.
- **Images with an ICC profile:**
  - a non-sRGB profile (Display P3, Adobe RGB, CMYK, ...) is converted to sRGB pixels;
  - a grayscale image (`L`, or `LA` with its alpha kept) with a Gray profile now
    comes out as an sRGB RGB(A) image;
  - a profile that cannot be applied (unreadable, or made for another colour space
    than the image, e.g. a Gray profile on an RGB image) is dropped with a log
    warning and the pixels are left as they are, so the output never carries a
    profile that contradicts its pixels;
  - an sRGB profile is dropped without touching the pixels. WebP and JPEG output never
    carried it; AVIF and PNG output are now slightly smaller.

  Set `STDIMAGE_CONVERT_TO_SRGB = False` to keep the v1.2.0 behaviour (AVIF/PNG then
  keep the profile again). Without littlecms in Pillow the conversion is skipped with a
  log warning. sRGB is recognised by the profile description containing "sRGB".
- **`JPEGField` is unchanged**: no EXIF, sRGB or sharpen changes, byte-identical output.
  Its variations may only set `"format": "JPEG"` and cannot use `sharpen`. A
  `JPEGField` declared without `variations=` takes `STDIMAGE_DEFAULT_VARIATIONS`
  without their `format` and `sharpen` keys (it always writes JPEG, as before).

### Deprecations

- `kwargs["format"]` in a variation emits a `DeprecationWarning`, once per model
  field when the model class is created. Historical models that migrations build and
  `Field.clone()` never warn, so old migrations that still contain
  `kwargs["format"]` run under `-W error` once the models are fixed. It still works as
  before: it switches the encoder but the file keeps the `.webp` extension. Use the
  top-level `format` key instead and re-render the variation (the file name then
  changes to the new extension). Setting both to different formats raises
  `ValueError`. Nothing is removed in this release.

### Things to check when upgrading

These only affect code that goes beyond the documented API or opts into the new keys:

- A top-level `format` key that an old configuration carried but v1.2.0 ignored now
  takes effect (new extension) or raises `ValueError` if it is not a known format.
- A subclass that overrides `get_variation_name(file_name, variation_name)` with the
  old two-argument signature keeps working, but a variation of that field that sets
  `format` makes it raise `TypeError`: accept a keyword-only `ext` (or `**kwargs`).
- `render_variations()` now passes a caching proxy (`SourceCachingStorage`) as
  `storage` to `render_variation`. It forwards every attribute and method to the real
  storage but is not a `Storage` subclass, so an override that checks
  `isinstance(storage, ...)` sees a different type.
- Fields added in migrations created from now on have no `variations=`: in a data
  migration (`RunPython`) their historical model uses the default variation set at the
  time the migration runs.
- AVIF output rendered with `--workers > 1` uses fewer encoder threads; the bytes may
  differ slightly from a single-threaded render.
- `--prune` deletes every `<base>.<name>.<webp|avif|png|jpeg>` file that sits next to
  an original of the selected fields and that no `FileField`/`ImageField` value and no
  current variation references. A file used only from elsewhere (a URL hard-coded in
  rich text, a template, another service) is deleted too: run `--dry-run` first and
  check the list.
- Rendering (`rendervariations` without `--prune`) reads rows through the model's
  `_default_manager`, as v1.2.0 did, while `--prune` protects files through
  `_base_manager`. Rows hidden by a soft-delete default manager keep their files but
  do not get new variations; render them separately if they may be restored.
- Unchanged and known: `ImageFile.LOAD_TRUNCATED_IMAGES = True` is still set on import;
  an RGBA source with the deprecated `kwargs["format"] = "JPEG"` still fails as in
  v1.2.0 (use `"format": "JPEG"`, which flattens).

### Upgrade

1. Change the pin to `v1.3.0`. `python manage.py makemigrations --check` reports
   "No changes detected". No other action is needed.
2. Optional, to move to a new variation set (e.g. AVIF cards):
   1. change `STDIMAGE_DEFAULT_VARIATIONS` (or the field's `variations`) and the
      templates that use removed variations;
   2. `python manage.py rendervariations <fields> --workers 4` renders the new
      variations (existing files are skipped without `--replace`);
   3. `python manage.py rendervariations <fields> --only small,medium --replace`
      re-renders variations whose options changed;
   4. `python manage.py rendervariations <fields> --prune --dry-run`, check the list;
   5. `python manage.py rendervariations <fields> --prune`.

### Decisions

- `StdImageField.deconstruct()` and `JPEGField.deconstruct()` drop `variations` (no
  `STDIMAGE_VARIATIONS_IN_MIGRATIONS` setting); a subclass that overrides
  `deconstruct()` gets them from `super()` as in v1.2.0; `clone()` keeps them.
- Pruning is a `rendervariations --prune` flag, not a separate command.
- ICC → sRGB conversion is on by default, with `STDIMAGE_CONVERT_TO_SRGB` to turn it
  off.
- `get_variation_name` receives `ext` only for variations with an explicit `format`
  (no signature inspection), so old overrides never see it.
- `"format": "JPEG"` flattens transparency onto white.
- From the optional list only `sharpen` is in this release. Deferred: skipping
  variations larger than the source, variation sizes without reading the file,
  multi-format variations, format by source type, `STDIMAGE_FORMAT_DEFAULTS`,
  renaming `is_smaller`, replacing the pre-reduce loop, and changing
  `LOAD_TRUNCATED_IMAGES` (documented instead).
