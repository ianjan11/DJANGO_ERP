"""Fetching tenant database passwords from a secrets manager.

Plug in your real backend (AWS Secrets Manager, Vault, GCP Secret Manager...)
via settings.TENANT_SECRETS_BACKEND = "dotted.path.ToYourBackend".
"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Protocol

from django.conf import settings
from django.utils.module_loading import import_string


class SecretsBackend(Protocol):
    def get_password(self, reference: str) -> str: ...


class EnvSecretsBackend:
    """Development only: the reference is the name of an environment variable."""

    def get_password(self, reference: str) -> str:
        return os.environ[reference]


@lru_cache(maxsize=1)
def _backend() -> SecretsBackend:
    path = getattr(
        settings,
        "TENANT_SECRETS_BACKEND",
        "platform_registry.tenancy.secrets.EnvSecretsBackend",
    )
    return import_string(path)()


def get_password(reference: str) -> str:
    return _backend().get_password(reference)
