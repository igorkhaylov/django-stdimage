[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Fork of](https://img.shields.io/badge/fork%20of-codingjoe%2Fdjango--stdimage-blue)](https://github.com/codingjoe/django-stdimage)

# Django Standardized Image Field

> **This is a maintained fork** of [codingjoe/django-stdimage](https://github.com/codingjoe/django-stdimage)
> with compatibility fixes for Django 5+, WebP and AVIF output, and other improvements.
> Source: [github.com/igorkhaylov/django-stdimage](https://github.com/igorkhaylov/django-stdimage)

> **Note:** If you are starting a new project, consider [django-pictures](https://github.com/codingjoe/django-pictures) —
> a modern alternative with responsive image support.

## Why would I want this?

This is a drop-in replacement for the [Django ImageField](https://docs.djangoproject.com/en/1.8/ref/models/fields/#django.db.models.ImageField) that provides a standardized way to handle image uploads.
It is designed to be as easy to use as possible, and to provide a consistent interface for all image fields.
It allows images to be presented in various size variants (eg:thumbnails, mid, and hi-res versions)
and it provides a way to handle images that are too large with validators.


## Features

Django Standardized Image Field implements the following features:

* [Django-Storages](https://django-storages.readthedocs.io/en/latest/) compatible (eg: S3, Azure, Google Cloud Storage, etc)
* Resizes images to different sizes
* Per-variation output format: WebP (default), AVIF, JPEG or PNG
* Access thumbnails on model level, no template tags required
* Preserves original images
* Can be rendered asynchronously (ie as a [Celery job](https://realpython.com/asynchronous-tasks-with-django-and-celery/))
* Restricts acceptable image dimensions
* Renames a file to a standardized name format (using a callable `upload_to` function, see below)
* Re-renders, partially re-renders and prunes variations with a management command,
  in parallel if you like

## Installation

This fork is **not published on PyPI**. Install directly from GitHub.

### pip

```bash
pip install git+https://github.com/igorkhaylov/django-stdimage.git@v1.3.0
```

With optional extras:

```bash
# With progressbar support for the rendervariations command
pip install "git+https://github.com/igorkhaylov/django-stdimage.git@v1.3.0#egg=django-stdimage[progressbar]"

# With Django REST Framework serializer
pip install "git+https://github.com/igorkhaylov/django-stdimage.git@v1.3.0#egg=django-stdimage[drf]"
```

### Poetry

```bash
poetry add git+https://github.com/igorkhaylov/django-stdimage.git@v1.3.0
```

Or add manually to `pyproject.toml`:

```toml
[tool.poetry.dependencies]
django-stdimage = { git = "https://github.com/igorkhaylov/django-stdimage.git", tag = "v1.3.0" }
```

### uv

```bash
uv add git+https://github.com/igorkhaylov/django-stdimage.git@v1.3.0
```

### PDM

```bash
pdm add git+https://github.com/igorkhaylov/django-stdimage.git@v1.3.0
```

### Pipenv

```bash
pipenv install git+https://github.com/igorkhaylov/django-stdimage.git@v1.3.0#egg=django-stdimage
```

### requirements.txt

```
django-stdimage @ git+https://github.com/igorkhaylov/django-stdimage.git@v1.3.0
```

---

After installation, add `'stdimage'` to `INSTALLED_APPS` in your `settings.py`:

```python
INSTALLED_APPS = [
    ...
    'stdimage',
]
```

## Usage

`StdImageField` works just like Django's own
[ImageField](https://docs.djangoproject.com/en/dev/ref/models/fields/#imagefield)
except that it automatically generates size variations of uploaded images.

### Quick start

The simplest usage requires no configuration — default variations are included out of the box:

```python
from django.db import models
from stdimage import StdImageField


class MyModel(models.Model):
    image = StdImageField(upload_to='path/to/img')
```

This will automatically create the following variations for every uploaded image:

| Variation     | Width  | Height | Crop  |
|---------------|--------|--------|-------|
| `thumbnail`   | 100px  | 100px  | Yes   |
| `small`       | 400px  | auto   | No    |
| `medium`      | 800px  | auto   | No    |
| `large`       | 1920px | auto   | No    |

All variations are saved in **WebP** format with quality 85 (see
[Output formats](#output-formats) to change that per variation).

#### Project-wide default variations

To use a different default set for every `StdImageField` that does not declare its own
`variations`, define `STDIMAGE_DEFAULT_VARIATIONS` in your Django settings. It has the
same shape as the `variations` argument (dicts or `(width, height, crop)` tuples):

```python
# settings.py
STDIMAGE_DEFAULT_VARIATIONS = {
    "thumbnail": {"width": 150, "height": 150, "crop": True},
    "card": {"width": 600, "height": None},
}
```

Resolution order for a field declared without `variations`:

1. `variations=...` passed to the field (always wins; `variations={}` means none);
2. `settings.STDIMAGE_DEFAULT_VARIATIONS`, when the setting is defined (`{}` disables
   default variations project-wide);
3. the built-in defaults from the table above, when the setting is not defined.

The resolved set is read when the field is created (model import time). Variations
are **not** written into migrations (they do not change the database schema: the
column only stores the path of the original), so changing the setting or a field's
`variations` never needs `makemigrations`. Existing files need
[`rendervariations`](#re-rendering-variations) to produce the new sizes.
A field subclass that overrides `deconstruct()` still finds `variations` in the
kwargs returned by `super().deconstruct()`, as in v1.2.0: remove them there
(`kwargs.pop("variations")`) to keep them out of its migrations.

> **Historical models.** Old migrations that pass `variations=` to the field still load.
> A field added in a migration created with v1.3.0 or later has no `variations=` in
> it, so in a data migration (`RunPython`) its historical model uses the default set
> in force when the migration runs, not the field's explicit variations. This only
> matters for data migrations that save images through historical models.

Access variations on the model instance:

```python
obj = MyModel.objects.get(pk=1)

obj.image.url            # original image
obj.image.thumbnail.url  # 100x100 cropped thumbnail
obj.image.small.url      # 400px wide
obj.image.medium.url     # 800px wide
obj.image.large.url      # 1920px wide
```

In templates:

```html
<img src="{{ object.image.thumbnail.url }}" alt="">
<img src="{{ object.image.medium.url }}" alt="">
```

### DRF Serializer

The package includes a serializer for Django REST Framework. Install with the `drf` extra (see Installation above).

```python
from rest_framework import serializers
from stdimage.serializers import StdImageSerializer

from .models import MyModel


class MyModelSerializer(serializers.ModelSerializer):
    image = StdImageSerializer()

    class Meta:
        model = MyModel
        fields = '__all__'
```

The serializer returns a dictionary with URLs for the original image and each variation:

```json
{
    "image": {
        "original": "/media/path/to/img/image.jpg",
        "thumbnail": "/media/path/to/img/image.thumbnail.webp",
        "small": "/media/path/to/img/image.small.webp",
        "medium": "/media/path/to/img/image.medium.webp",
        "large": "/media/path/to/img/image.large.webp"
    }
}
```

If the image field is empty, the serializer returns `null`.

### Custom variations

You can also define your own variations instead of using the defaults.
Variations are specified within a dictionary. The key will be the attribute referencing the resized image.
A variation can be defined both as a tuple or a dictionary.

Example:

```python
from django.db import models
from stdimage import StdImageField, JPEGField


class MyModel(models.Model):
    # works just like django's ImageField
    image = StdImageField(upload_to='path/to/img')

    # creates a thumbnail resized to maximum size to fit a 100x75 area
    image = StdImageField(upload_to='path/to/img',
                          variations={'thumbnail': {'width': 100, 'height': 75}})

    # is the same as dictionary-style call
    image = StdImageField(upload_to='path/to/img', variations={'thumbnail': (100, 75)})

    # JPEGField variations are converted to JPEGs.
    jpeg = JPEGField(
        upload_to='path/to/img',
        variations={'full': (None, None), 'thumbnail': (100, 75)},
    )

    # creates a thumbnail resized to 100x100 croping if necessary
    image = StdImageField(upload_to='path/to/img', variations={
        'thumbnail': {"width": 100, "height": 100, "crop": True}
    })

    ## Full ammo here. Please note all the definitions below are equal
    image = StdImageField(upload_to='path/to/img', blank=True, variations={
        'large': (600, 400),
        'thumbnail': (100, 100, True),
        'medium': (300, 200),
    }, delete_orphans=True)
```

`JPEGField` is identical to `StdImageField` but converts all images to JPEG format regardless of the original file type.
Its output is unchanged in v1.3.0: it gets none of the format, EXIF, sRGB or sharpen
changes described below. A `JPEGField` variation may only set `"format": "JPEG"` and
cannot use `sharpen`; a `JPEGField` without `variations=` uses the default variations
with their `format` and `sharpen` keys left out.

### Output formats

A variation can choose its output format with the optional top-level `format` key
(case insensitive). It sets the encoder, its default options and the file extension:

```python
image = StdImageField(upload_to='path/to/img', variations={
    'small': {'width': 400},                                   # WebP, as before
    'card': {'width': 640, 'format': 'AVIF', 'kwargs': {'quality': 60}},
    'print': {'width': 1600, 'format': 'JPEG'},
    'diagram': {'width': 800, 'format': 'PNG'},
})
```

| `format`  | Extension | Default `kwargs`                                  | Mode                                     |
|-----------|-----------|---------------------------------------------------|------------------------------------------|
| (not set) | `.webp`   | `quality=85, method=4` (exactly as in v1.2.0)     | RGBA if the image has alpha, else RGB    |
| `WEBP`    | `.webp`   | `quality=85, method=4`                            | RGBA if the image has alpha, else RGB    |
| `AVIF`    | `.avif`   | `quality=60, speed=6`                             | RGBA if the image has alpha, else RGB    |
| `JPEG`    | `.jpeg`   | `quality=85, optimize=True, progressive=True`     | RGB, transparency flattened onto white   |
| `PNG`     | `.png`    | `optimize=True`                                   | the original mode when PNG can store it  |

The variation's `kwargs` are passed to `Image.save()` on top of these defaults. An
unknown `format` raises `ValueError` when the field is created. The file name is
`<original name>.<variation>.<extension>`, e.g. `news/2026/a.card.avif`.

**`kwargs["format"]` is deprecated.** Before v1.3.0 the only way to change the encoder
was `'kwargs': {'format': 'JPEG'}`, which writes a JPEG into a file named `.webp`. That
still works the same way (the file name keeps the `.webp` extension, because existing
files and URLs use it), but it emits a `DeprecationWarning` (once per model field;
not for the historical models of old migrations). To migrate, move it to the
top-level `format` key and re-render the variation
(`rendervariations app.Model.field --only <name> --replace`, then `--prune`, see below):
the file name changes to the new extension. Setting both keys to different formats
raises `ValueError`.

**Custom `get_variation_name`.** `StdImageFieldFile.get_variation_name(file_name,
variation_name, *, ext="webp")` now has a keyword-only `ext`. It is passed only for
variations that set `format`, so a subclass that overrides the method with the old
two-argument signature keeps working as long as its variations do not use `format`.
If they do, the override must accept `ext` (or `**kwargs`); otherwise it raises
`TypeError`.

### AVIF

AVIF files are 20–25% smaller than WebP at the same quality, and browsers without
AVIF support need a fallback. Things to check:

* Pillow reads and writes AVIF only if it was built with libavif (Pillow ≥ 11.2):
  `python -c "from PIL import features; print(features.check('avif'))"`.
* `python manage.py check` reports `stdimage.E001` for every variation whose explicit
  `format` needs a codec this Pillow build lacks. Variations without `format` are never
  checked, so projects that do not use the new key see no new errors.
* If you serve media files with nginx (`FileSystemStorage`), make sure `mime.types`
  has `image/avif avif;`. S3 storages take the content type from the extension,
  which Python 3.13 knows.
* Don't put an AVIF file in a bare `<img>`. Pair it with a WebP or JPEG fallback in
  `<picture>`:

  ```html
  <picture>
    <source type="image/avif" srcset="{{ object.image.card.url }}">
    <img src="{{ object.image.small.url }}" alt="">
  </picture>
  ```

* The AVIF encoder uses one thread per CPU by default (`max_threads`); see
  `rendervariations --workers`.

### Image processing

* **EXIF orientation.** Photos with an EXIF orientation (2–8, e.g. portrait photos from
  phones) are rotated *before* resizing, so `width`, `height` and `crop` apply to the
  image as it is displayed. Before v1.3.0 a portrait 4000×3000 photo with `width=400`
  became 300×400 instead of 400×533. Existing files keep their size until they are
  re-rendered; images without an EXIF orientation render exactly as before.
* **Colour profiles.** A source with a non-sRGB ICC profile (Display P3, Adobe RGB,
  CMYK, gray) is converted to sRGB, and no profile is embedded in the variation, so all
  formats show the same colours (WebP used to drop the profile while AVIF kept it).
  An sRGB profile is simply dropped. Set `STDIMAGE_CONVERT_TO_SRGB = False` to turn
  this off. Without littlecms in the Pillow build the conversion is skipped with a
  warning in the log. EXIF and XMP metadata (GPS, camera) are never copied to
  variations.
* **Sharpening.** A strong downscale (e.g. 4000 → 640 px) softens the image. A
  variation can apply an unsharp mask after resizing:

  ```python
  'card': {'width': 640, 'format': 'AVIF',
           'sharpen': {'radius': 0.6, 'percent': 60, 'threshold': 2}},
  ```

  The keys are those of `PIL.ImageFilter.UnsharpMask` (any subset). Sharpening is
  skipped when the image is not downscaled, the alpha channel is never sharpened, and
  sharpened files are bigger (about +16% in our measurements).
* **Truncated images.** `stdimage` sets `PIL.ImageFile.LOAD_TRUNCATED_IMAGES = True` when
  it is imported, which affects Pillow in the whole process. This is unchanged.

### Upload to function

You can use a function for the `upload_to` argument. Using [Django Dynamic Filenames][dynamic_filenames].[dynamic_filenames]: https://github.com/codingjoe/django-dynamic-filenames

This allows images to be given unique paths and filenames based on the model instance.

Example

```python
from django.db import models
from stdimage import StdImageField
from dynamic_filenames import FilePattern

upload_to_pattern = FilePattern(
    filename_pattern='my_model/{app_label:.25}/{model_name:.30}/{uuid:base32}{ext}',
)


class MyModel(models.Model):
    # works just like django's ImageField
    image = StdImageField(upload_to=upload_to_pattern)
```

### Validators
The `StdImageField` doesn't implement any size validation out-of-the-box.
However, Validation can be specified using the validator attribute
and using a set of validators shipped with this package.
Validators can be used for both Forms and Models.

Example

```python
from django.db import models
from stdimage.validators import MinSizeValidator, MaxSizeValidator
from stdimage.models import StdImageField


class MyClass(models.Model):
    image1 = StdImageField(validators=[MinSizeValidator(800, 600)])
    image2 = StdImageField(validators=[MaxSizeValidator(1028, 768)])
```

**CAUTION:** The MaxSizeValidator should be used with caution.
As storage isn't expensive, you shouldn't restrict upload dimensions.
If you seek prevent users form overflowing your memory you should restrict the HTTP upload body size.

### Deleting images

Django [dropped support](https://docs.djangoproject.com/en/dev/releases/1.3/#deleting-a-model-doesn-t-delete-associated-files)
for automated deletions in version 1.3.

Since version 5, this package supports a `delete_orphans` argument. It will delete
orphaned files, should a file be deleted or replaced via a Django form and the object with
the `StdImageField` be deleted. It will not delete files if the field value is changed or
reassigned programatically. In these rare cases, you will need to handle proper deletion
yourself.

```python
from django.db import models
from stdimage.models import StdImageField


class MyModel(models.Model):
    image = StdImageField(
        upload_to='path/to/files',
        variations={'thumbnail': (100, 75)},
        delete_orphans=True,
        blank=True,
    )
```

### Async image processing
Tools like celery allow to execute time-consuming tasks outside of the request. If you don't want
to wait for your variations to be rendered in request, StdImage provides you the option to pass an
async keyword and a 'render_variations' function that triggers the async task.
Note that the callback is not transaction save, but the file variations will be present.
The example below is based on celery.

`tasks.py`:
```python
from django.apps import apps

from celery import shared_task

from stdimage.utils import render_variations


@shared_task
def process_photo_image(file_name, variations, replace=True):
    # The storage object cannot travel through Celery's JSON serializer: the task
    # uses the default storage (import and pass your field's storage if it differs).
    render_variations(file_name, variations, replace=replace)
    obj = apps.get_model('myapp', 'Photo').objects.get(image=file_name)
    obj.processed = True
    obj.save()
```

`models.py`:
```python
from django.db import models
from stdimage.models import StdImageField

from .tasks import process_photo_image

def image_processor(file_name, variations, storage, replace=True, **kwargs):
    process_photo_image.delay(file_name, variations, replace)
    return False  # prevent default rendering

class AsyncImageModel(models.Model):
    image = StdImageField(
        # above task definition can only handle one model object per image filename
        upload_to='path/to/file/', # or use a function
        render_variations=image_processor  # pass boolean or callable
    )
    processed = models.BooleanField(default=False)  # flag that could be used for view querysets
```

The callable is called with the keyword arguments `file_name`, `variations` and
`storage` when an image is saved, and with `file_name`, `variations`, `replace` and
`storage` by the [`rendervariations`](#re-rendering-variations) command (which passes
`replace=False` unless `--replace` is given, and the selected variations with
`--only`). Accept `replace` with a default (or `**kwargs`) so both callers work.

The `variations` dict only holds plain JSON types (the `format` and `sharpen` keys
included), so it survives Celery's JSON serializer; `render_variations` reads the
source file once for all variations.

### Re-rendering variations
You might have added or changed variations to an existing field. That means you will need to render new variations.
This can be accomplished using a management command.
```bash
python manage.py rendervariations 'app_name.model_name.field_name' [...] [--replace] [-i/--ignore-missing] [--only NAMES] [--workers N]
python manage.py rendervariations 'app_name.model_name.field_name' [...] --prune [--dry-run]
```
The `replace` option will replace all existing files.
Without it, variations that already exist are skipped, so a newly added variation can
be rendered with a plain run.
The `ignore-missing` option will suspend 'missing source file' errors and keep
rendering variations for other files. Otherwise, the command will stop on first missing file.

* `--only small,card` renders only the listed variations; with `--replace` it
  re-renders only them (e.g. after changing the quality of one variation). An unknown
  name is an error.
* `--workers N` renders `N` images in parallel threads (default 1). Pillow releases
  the GIL while decoding, resizing and encoding, so threads scale. AVIF variations
  without an explicit `max_threads` get `max(1, CPUs // N)` encoder threads.
  `-i` and the progress bar work as usual.
* `--prune` deletes variation files the field no longer defines, such as the files of a
  removed variation (`a.thumbnail.webp`) or of an old extension (`a.small.webp` after
  `small` moved to AVIF). It renders nothing. `--dry-run` lists the files and their
  sizes without deleting them; always run it first. `--prune` cannot be combined with
  `--replace` or `--only`, and ignores `-i` and `--workers`.

What `--prune` considers and what it keeps:

* Only files named `<base>.<name>.<ext>` in the directory of one of the field's
  originals, where `<base>` is that original's name without its extension, `<name>`
  matches `[\w-]+` and `<ext>` is `webp`, `avif`, `jpeg` or `png`.
* It never deletes a file that is the value of any `FileField`/`ImageField`/
  `StdImageField` of any installed model (so `photo.2023.png` of another model is not
  taken for variation `2023` of `photo.jpg`), nor any variation that any
  `StdImageField` expects for any of its files. A file used by several fields keeps the
  variations of all of them.
* Rows are read with `_base_manager`, so files of rows hidden by a custom default
  manager (e.g. soft deletion) are kept. All database reads (the originals, then the
  protection list) happen before the first directory is listed; if a model's table
  cannot be read, nothing is deleted. Rows saved while prune runs are not touched.
  Rendering, on the other hand, reads rows through `_default_manager` (as before), so
  hidden rows do not get new variations.
* Anything else that matches the pattern is deleted, also a file that is only used
  from outside the database fields (e.g. a URL hard-coded in rich text). Check the
  `--dry-run` list.
* Each directory is listed once (`storage.listdir`), so on S3 it costs a few requests
  per directory, not per image, plus one size request (`HEAD`) per file it deletes.

Switching to a new variation set, e.g. after changing `STDIMAGE_DEFAULT_VARIATIONS`:

```bash
python manage.py rendervariations app.Model.image app.Other.photo --workers 4  # render new variations
python manage.py rendervariations app.Model.image --only small --replace         # re-render changed ones
python manage.py rendervariations app.Model.image app.Other.photo --prune --dry-run
python manage.py rendervariations app.Model.image app.Other.photo --prune
```

Update templates that use a removed variation (e.g. `.thumbnail`) before pruning.
