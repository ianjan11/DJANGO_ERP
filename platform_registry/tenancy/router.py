"""Database router.

Every app falls in one of three groups (set in settings):

  tenant   settings.TENANT_APP_LABELS         tables live ONLY in tenant DBs
  shared   settings.TENANT_SHARED_APP_LABELS  tables in the registry AND in
                                              every tenant DB (e.g. contenttypes)
  registry everything else                    tables live ONLY in "default"

Reads and writes of tenant models without a tenant context raise
NoTenantSelected instead of silently falling back to "default".
"""
from __future__ import annotations

from django.conf import settings

from .constants import TENANT_ALIAS_PREFIX
from .context import NoTenantSelected, get_current_tenant

REGISTRY_ALIAS = "default"


class TenantRouter:
    def __init__(self):
        self.tenant_apps = frozenset(getattr(settings, "TENANT_APP_LABELS", ()))
        self.shared_apps = frozenset(getattr(settings, "TENANT_SHARED_APP_LABELS", ()))

    def _kind(self, app_label: str) -> str:
        if app_label in self.tenant_apps:
            return "tenant"
        if app_label in self.shared_apps:
            return "shared"
        return "registry"

    def _route(self, model) -> str:
        kind = self._kind(model._meta.app_label)
        if kind == "registry":
            return REGISTRY_ALIAS
        ctx = get_current_tenant()
        if kind == "tenant":
            if ctx is None:
                raise NoTenantSelected(
                    f"{model.__name__} is a tenant model but no tenant is "
                    "selected; refusing to fall back to the registry database."
                )
            return ctx.alias
        # shared: follow the tenant if there is one, else the registry
        return ctx.alias if ctx else REGISTRY_ALIAS

    def db_for_read(self, model, **hints):
        return self._route(model)

    def db_for_write(self, model, **hints):
        return self._route(model)

    def allow_relation(self, obj1, obj2, **hints):
        kinds = {self._kind(obj1._meta.app_label), self._kind(obj2._meta.app_label)}
        if kinds == {"registry", "tenant"}:
            return False  # no cross-database foreign keys
        return None  # defer to Django (allowed when both are in the same DB)

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        is_tenant_db = db.startswith(TENANT_ALIAS_PREFIX)
        kind = self._kind(app_label)
        if kind == "tenant":
            return is_tenant_db
        if kind == "shared":
            return is_tenant_db or db == REGISTRY_ALIAS
        return db == REGISTRY_ALIAS
