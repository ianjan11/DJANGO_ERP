from django.core.files.storage import FileSystemStorage


class PrivateExportStorage(FileSystemStorage):
    """
    Storage for generated exports.

    `url()` always raises. Django's FileSystemStorage falls back to MEDIA_URL
    when base_url is None, so setting base_url=None is NOT enough to make
    files unreachable by URL. Files can only leave through `export_download`.

    For S3 or another backend, subclass it and override `url()` the same way.
    """

    def url(self, name):
        raise ValueError("Export files are private and have no public URL.")



class PrivateImportStorage(FileSystemStorage):

    def url(self, name):
        raise ValueError("Import files are private and have no public URL.")