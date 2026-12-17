from django.core.files.storage import FileSystemStorage


class MyFileSystemStorage(FileSystemStorage):
    pass


class CountingFileSystemStorage(FileSystemStorage):
    """FileSystemStorage that records the name of every opened file."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.opened = []

    def _open(self, name, mode="rb"):
        self.opened.append(name)
        return super()._open(name, mode)

    def open_count(self, name):
        return self.opened.count(name)

    def reset(self):
        self.opened.clear()
