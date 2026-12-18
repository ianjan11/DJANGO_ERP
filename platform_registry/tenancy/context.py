from __future__ import annotations

import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass


class NoTenantSelected(RuntimeError):
    """A tenant-scoped query ran with no tenant context (fail closed)."""


@dataclass(frozen=True)
class TenantContext:
    account_id: uuid.UUID
    account_code: str
    alias: str  # Django connection alias to use for tenant data


# ContextVar (not threading.local) so it is correct under ASGI/async and is
# copied into asyncio tasks and asgiref's sync_to_async threads.
_current_tenant: ContextVar[TenantContext | None] = ContextVar(
    "current_tenant", default=None
)


def get_current_tenant() -> TenantContext | None:
    return _current_tenant.get()


def require_current_tenant() -> TenantContext:
    ctx = _current_tenant.get()
    if ctx is None:
        raise NoTenantSelected(
            "No tenant selected. Resolve a tenant in middleware, or wrap the "
            "code in tenant_context(...) (Celery tasks, management commands)."
        )
    return ctx


def set_current_tenant(ctx: TenantContext | None) -> Token:
    return _current_tenant.set(ctx)


def reset_current_tenant(token: Token) -> None:
    _current_tenant.reset(token)
