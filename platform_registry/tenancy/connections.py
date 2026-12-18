"""Dynamic registration of tenant connections with Django.

Each tenant gets a Django connection alias (see TenantInfo.alias). Aliases are
registered on first use and kept in a bounded LRU. Connections are closed at
the end of every tenant_
context(), so with a pooler (PgBouncer / Neon pooler)
no Postgres connection is held between requests and eviction only has to drop
configuration, never a live socket.

Two flavours per tenant:
  pooled (default)  -> pooler endpoint, for request traffic
  direct            -> direct endpoint, for migrations and admin work
                       (transaction poolers break advisory locks etc.)
"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from contextlib import contextmanager, suppress

from django.conf import settings
from django.db import connections

from .context import TenantContext, reset_current_tenant, set_current_tenant
from .lookup import TenantInfo
from .secrets import get_password

logger = logging.getLogger(__name__)

DIRECT_SUFFIX = "_direct"


def build_connection_settings(info: TenantInfo, direct: bool = False) -> dict:

    return {
        "ENGINE": getattr(
            settings, "TENANT_DB_ENGINE", "django.db.backends.postgresql"
        ),
        "NAME": info.database_name,
        "USER": info.db_user,
        "PASSWORD": get_password(info.secret_reference),
        "HOST": info.host if direct else info.runtime_host,
        "PORT": info.port if direct else info.runtime_port,
        "OPTIONS": {"sslmode": info.ssl_mode},
        "CONN_MAX_AGE": 0,
        # MUST stay False. Django's ATOMIC_REQUESTS wraps every view in a
        # transaction on *every registered alias*, which would open
        # transactions on all cached tenants. Use
        # transaction.atomic(using=get_current_tenant().alias) instead.
        "ATOMIC_REQUESTS": False,
        # Transaction-mode poolers don't support server-side cursors.
        "DISABLE_SERVER_SIDE_CURSORS": not direct,
    }


class TenantConnectionRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        # alias -> number of active tenant_context() users; ordered by recency
        self._entries: OrderedDict[str, int] = OrderedDict()

    @property
    def max_size(self) -> int:
        return getattr(settings, "TENANT_MAX_CACHED_CONNECTIONS", 50)

    def acquire(self, info: TenantInfo, direct: bool = False) -> str:
        alias = info.alias + (DIRECT_SUFFIX if direct else "")

        with self._lock:
            known = alias in self._entries

        new_settings = None
        if not known:
            # Secrets-manager call happens outside the lock.
            new_settings = build_connection_settings(info, direct)

        with self._lock:
            if alias not in self._entries:
                self._evict_idle(room_for=1)
                connections.databases[alias] = new_settings or build_connection_settings(
                    info, direct
                )
                # Aliases added after startup need Django's defaults filled in.
                connections.ensure_defaults(alias)
                connections.prepare_test_settings(alias)
                self._entries[alias] = 0
            self._entries[alias] += 1
            self._entries.move_to_end(alias)
        return alias

    def release(self, alias: str) -> None:
        # Close this thread's connection for the alias; the pooler keeps the
        # real server connection warm.
        try:
            connections[alias].close()
        except Exception:  # never mask the response because of cleanup
            logger.exception("Failed to close tenant connection %s", alias)
        with self._lock:
            if alias in self._entries:
                self._entries[alias] = max(0, self._entries[alias] - 1)

    def forget(self, info: TenantInfo) -> None:
        """Drop cached config for a tenant (secret rotated, server moved).
        Idle aliases only; busy ones are picked up on a later eviction."""
        with self._lock:
            for alias in (info.alias, info.alias + DIRECT_SUFFIX):
                if self._entries.get(alias) == 0:
                    self._drop(alias)

    def _evict_idle(self, room_for: int) -> None:
        while len(self._entries) + room_for > self.max_size:
            victim = next((a for a, n in self._entries.items() if n == 0), None)
            if victim is None:
                logger.warning("All %d tenant aliases busy; exceeding cap", len(self._entries))
                return
            self._drop(victim)

    def _drop(self, alias: str) -> None:
        self._entries.pop(alias, None)
        connections.databases.pop(alias, None)
        with suppress(AttributeError):  # no connection object in this thread
            del connections[alias]


registry = TenantConnectionRegistry()


@contextmanager
def tenant_context(info: TenantInfo, direct: bool = False):
    """Run a block with `info`'s database as the current tenant.

    Used by the middleware, and directly by Celery tasks, management commands
    and shell sessions. Pass direct=True for migrations.
    """
    alias = registry.acquire(info, direct=direct)
    ctx = TenantContext(
        account_id=info.account_id,
        account_code=info.account_code,
        alias=alias,
    )
    token = set_current_tenant(ctx)
    try:
        yield ctx
    finally:
        reset_current_tenant(token)
        registry.release(alias)
