from django.db import models

from stdimage import StdImageField


class BCModel(models.Model):
    """Variations differ from the ones in migrations/0001_initial.py on purpose."""

    # The migration was generated with a "thumbnail" and a "full" variation.
    picture = StdImageField(
        upload_to="bc/",
        variations={
            "small": {"width": 400},
            "card": (640, None),
        },
    )
    # The migration was generated with the built-in default set.
    photo = StdImageField(upload_to="bc/", blank=True)
