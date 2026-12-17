# Written as django-stdimage v1.2.0 makemigrations emitted it: ``variations=`` is
# part of the field kwargs. It must keep loading, and the current models (with
# other variations) must not produce a new migration.
import PIL.Image
from django.db import migrations, models

import stdimage.models


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="BCModel",
            fields=[
                (
                    "id",
                    models.AutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "picture",
                    stdimage.models.StdImageField(
                        force_min_size=False,
                        max_length=500,
                        upload_to="bc/",
                        variations={
                            "thumbnail": {
                                "height": 75,
                                "resample": PIL.Image.Resampling["LANCZOS"],
                                "width": 100,
                            },
                            "full": (None, None),
                        },
                    ),
                ),
                (
                    "photo",
                    stdimage.models.StdImageField(
                        blank=True,
                        force_min_size=False,
                        max_length=500,
                        upload_to="bc/",
                        variations={
                            "thumbnail": {"width": 100, "height": 100, "crop": True},
                            "small": {"width": 400, "height": None},
                            "medium": {"width": 800, "height": None},
                            "large": {"width": 1920, "height": None},
                        },
                    ),
                ),
            ],
        ),
    ]
