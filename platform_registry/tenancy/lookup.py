"""Registry lookup: account_code -> everything needed to connect, cached."""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache

from .constants import TENANT_ALIAS_PREFIX


@dataclass(frozen=True)
class TenantInfo:
    account_id: uuid.UUID
    account_code: str
    account_status: str
    database_id: uuid.UUID | None = None
    database_status: str = ""
    database_name: str = ""
    db_user: str = ""
    secret_reference: str = ""
    host: str = ""
    port: int = 5432
    pooler_host: str = ""
    pooler_port: int | None = None
    ssl_mode: str = "require"

    @property
    def has_database(self) -> bool:
        return self.database_id is not None

    @property
    def alias(self) -> str:
        return f"{TENANT_ALIAS_PREFIX}{self.database_id.hex}"

    @property
    def runtime_host(self) -> str:
        return self.pooler_host or self.host

    @property
    def runtime_port(self) -> int:
        return self.pooler_port or self.port


def _cache_key(account_code: str) -> str:
    return f"tenant-info:{account_code}"


def lookup_tenant(account_code: str) -> TenantInfo | None:
    """Return TenantInfo, or None if the account doesn't exist / is deleted.

    Hits the registry (default DB) at most once per TENANT_INFO_CACHE_TTL
    seconds per account. Misses are not cached.
    """
    key = _cache_key(account_code)
    info = cache.get(key)
    if info is not None:
        return info

    from ..models import AccountRegistry  # lazy: keep package import-safe

    account = (
        AccountRegistry.objects.select_related("database__server")
        .filter(account_code=account_code, deleted_at__isnull=True)
        .first()
    )
    if account is None:
        return None

    db = account.database
    if db is None:
        info = TenantInfo(
            account_id=account.id,
            account_code=account.account_code,
            account_status=account.status,
        )
    else:
        server = db.server
        info = TenantInfo(
            account_id=account.id,
            account_code=account.account_code,
            account_status=account.status,
            database_id=db.id,
            database_status=db.status,
            database_name=db.database_name,
            db_user=db.db_user,
            secret_reference=db.secret_reference,
            host=server.host,
            port=server.port,
            pooler_host=server.pooler_host,
            pooler_port=server.pooler_port,
            ssl_mode=server.ssl_mode,
        )

    cache.set(key, info, getattr(settings, "TENANT_INFO_CACHE_TTL", 30))
    return info


def invalidate_tenant_info(account_code: str) -> None:
    """Call when an account or its database changes status/location."""
    cache.delete(_cache_key(account_code))
