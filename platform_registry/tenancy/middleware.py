from __future__ import annotations

import logging

from django.conf import settings
from django.http import JsonResponse
from django.utils.module_loading import import_string

from ..models import AccountRegistry, TenantDatabase
from .connections import tenant_context
from .lookup import TenantInfo, lookup_tenant

logger = logging.getLogger(__name__)

DEFAULT_RESOLVERS = ["platform_registry.tenancy.resolvers.subdomain_resolver"]


def _error(code: str, detail: str, status: int, retry_after: int | None = None):
    response = JsonResponse({"error": code, "detail": detail}, status=status)
    if retry_after:
        response["Retry-After"] = str(retry_after)
    return response


class TenantMiddleware:
    """Resolve the tenant, gate on status, and bind its database.

    Place after SecurityMiddleware and BEFORE SessionMiddleware /
    AuthenticationMiddleware, so those already talk to the tenant database.
    """

    sync_capable = True
    async_capable = False

    def __init__(self, get_response):
        self.get_response = get_response
        paths = getattr(settings, "TENANT_RESOLVERS", DEFAULT_RESOLVERS)
        self.resolvers = [import_string(p) for p in paths]
        self.exempt = tuple(getattr(settings, "TENANT_EXEMPT_PATH_PREFIXES", ()))

    def __call__(self, request):
        # Platform-level routes (registry admin, health checks, signup) that
        # intentionally run without a tenant.
        if self.exempt and request.path_info.startswith(self.exempt):
            return self.get_response(request)

        account_code = self._resolve(request)
        info = lookup_tenant(account_code) if account_code else None
        if info is None:
            # Same answer for "no tenant" and "unknown tenant": don't let
            # callers probe which accounts exist.
            return _error("tenant_not_found", "Unknown account.", 404)

        rejection = self._gate(info)
        if rejection is not None:
            return rejection

        request.tenant = info
        with tenant_context(info):
            return self.get_response(request)

    def _resolve(self, request) -> str | None:
        for resolver in self.resolvers:
            code = resolver(request)
            if code:
                return code
        return None

    @staticmethod
    def _gate(info: TenantInfo):
        A, D = AccountRegistry.Status, TenantDatabase.Status

        if info.account_status == A.CLOSED:
            return _error("account_closed", "This account has been closed.", 410)
        if info.account_status == A.SUSPENDED:
            return _error("account_suspended", "This account is suspended.", 403)
        if info.has_database and info.database_status == D.MAINTENANCE:
            return _error(
                "maintenance", "Scheduled maintenance. Try again shortly.", 503, 60
            )
        if info.account_status == A.PROVISIONING or not info.has_database or (
            info.database_status == D.PROVISIONING
        ):
            return _error(
                "provisioning", "Your account is still being set up.", 503, 30
            )
        if info.account_status != A.ACTIVE or info.database_status != D.ACTIVE:
            logger.error(
                "Tenant %s unroutable: account=%s database=%s",
                info.account_code, info.account_status, info.database_status,
            )
            return _error("unavailable", "Account is unavailable.", 503)
        return None
