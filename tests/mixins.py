import shutil
import tempfile
from unittest import mock

from django.test import override_settings


class PermissionStubMixin:
    """self.grant / self.revoke with has_company_permission patched at `targets`."""
    permission_targets = ()

    def setup_permissions(self):
        self.granted = set()
        for target in self.permission_targets:
            p = mock.patch(target, side_effect=self._has_perm)
            p.start()
            self.addCleanup(p.stop)

    def _has_perm(self, user, company=None, permission=None, **kw):
        return (user.pk, company.pk, permission) in self.granted

    def grant(self, user, company, *perms):
        for p in perms:
            self.granted.add((user.pk, company.pk, p))

    def revoke(self, user, company, *perms):
        for p in perms:
            self.granted.discard((user.pk, company.pk, p))


class PrivateStorageMixin:
    def setup_storage(self, alias, backend):
        self._tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        ov = override_settings(STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
            alias: {"BACKEND": backend, "OPTIONS": {"location": self._tmp}},
        })
        ov.enable()
        self.addCleanup(ov.disable)