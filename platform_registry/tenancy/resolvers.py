"""Ways to work out which account a request is for.

A resolver takes the request and returns an account_code, or None if it
doesn't apply. The middleware uses the first resolver that returns a value
(settings.TENANT_RESOLVERS).
"""
from __future__ import annotations

import re

from django.conf import settings

from ..validators import ACCOUNT_CODE_PATTERN

_CODE_RE = re.compile(ACCOUNT_CODE_PATTERN)


def subdomain_resolver(request) -> str | None:
    """acme-corp.erp.example.com -> "acme_corp".

    DNS labels can't contain underscores, so hyphens in the subdomain map to
    underscores in the account_code. Requires TENANT_BASE_DOMAIN and a
    matching wildcard in ALLOWED_HOSTS (".erp.example.com").
    """
    base = getattr(settings, "TENANT_BASE_DOMAIN", "").strip(".").lower()
    if not base:
        return None
    host = request.get_host().split(":")[0].lower()
    suffix = "." + base
    if not host.endswith(suffix):
        return None
    label = host[: -len(suffix)]
    if "." in label:
        return None
    code = label.replace("-", "_")
    return code if _CODE_RE.fullmatch(code) else None


def header_resolver(request) -> str | None:
    """Reads settings.TENANT_HEADER_NAME (e.g. "X-Account-Code").

    Only safe behind a gateway that sets/overwrites the header, or when
    authentication separately proves the user belongs to that account.
    Disabled unless TENANT_HEADER_NAME is set.
    """
    name = getattr(settings, "TENANT_HEADER_NAME", None)
    if not name:
        return None
    value = request.headers.get(name, "").strip().lower()
    return value if _CODE_RE.fullmatch(value) else None
