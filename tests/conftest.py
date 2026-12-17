import io
import os

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image


@pytest.fixture
def imagedata():
    img = Image.new("RGB", (250, 250), (255, 55, 255))

    output = io.BytesIO()
    img.save(output, format="JPEG")

    return output


@pytest.fixture
def image_upload_file(imagedata):
    return SimpleUploadedFile("image.jpg", imagedata.getvalue())


def _empty_dir(path):
    for root, dirs, files in os.walk(path, topdown=False):
        for name in files:
            os.remove(os.path.join(root, name))
        for name in dirs:
            os.rmdir(os.path.join(root, name))


@pytest.fixture
def clean_media(settings):
    """Empty MEDIA_ROOT before and after the test, so upload names are predictable."""
    _empty_dir(settings.MEDIA_ROOT)
    yield settings.MEDIA_ROOT
    _empty_dir(settings.MEDIA_ROOT)
