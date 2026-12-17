from django.core.files.storage import default_storage

from .models import SourceCachingStorage, StdImageFieldFile


def render_variations(
    file_name,
    variations,
    replace=False,
    storage=default_storage,
    field_class=StdImageFieldFile,
):
    """Render all variations for a given field."""
    storage = SourceCachingStorage(storage, file_name)
    for variation in variations.values():
        field_class.render_variation(file_name, variation, replace, storage)
