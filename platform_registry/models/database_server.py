from django.db import models
from django.db.models import Count, F, Q

from .base import RegistryModel


class DatabaseServerQuerySet(models.QuerySet):
    def with_tenant_count(self):
        """Annotate the number of tenant databases that occupy capacity."""
        # Local import avoids a circular import at module load time.
        from .tenant_database import TenantDatabase

        occupying = [
            TenantDatabase.Status.PROVISIONING,
            TenantDatabase.Status.ACTIVE,
            TenantDatabase.Status.MAINTENANCE,
        ]
        return self.annotate(
            tenant_count=Count(
                "tenant_databases",
                filter=Q(tenant_databases__status__in=occupying),
            )
        )

    def available_for_provisioning(self, region=""):
        """Active servers with spare capacity, least loaded first.

        Call inside transaction.atomic() with select_for_update() on the
        chosen server row so two concurrent jobs cannot overfill it.
        """
        qs = (
            self.with_tenant_count()
            .filter(status=DatabaseServer.Status.ACTIVE)
            .filter(tenant_count__lt=F("max_tenants"))
        )
        if region:
            qs = qs.filter(region=region)
        return qs.order_by("tenant_count", "name")


class DatabaseServer(RegistryModel):

    class Provider(models.TextChoices):
        NEON = "NEON", "Neon"
        SELF_HOSTED = "SELF_HOSTED", "Self Hosted"
        OTHER = "OTHER", "Other"

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        MAINTENANCE = "MAINTENANCE", "Maintenance"
        DISABLED = "DISABLED", "Disabled"

    class SSLMode(models.TextChoices):
        DISABLE = "disable", "Disable"
        REQUIRE = "require", "Require"
        VERIFY_CA = "verify-ca", "Verify CA"
        VERIFY_FULL = "verify-full", "Verify Full"

    name = models.CharField(max_length=100, unique=True)

    provider = models.CharField(
        max_length=20,
        choices=Provider.choices,
        default=Provider.NEON,
    )
    region = models.CharField(max_length=50, blank=True)

    # Direct endpoint (used for DDL and migrations)
    host = models.CharField(max_length=255)
    port = models.PositiveIntegerField(default=5432)

    # Pooled endpoint (PgBouncer / Neon pooler) used for request traffic.
    # Leave blank to fall back to the direct endpoint.
    pooler_host = models.CharField(max_length=255, blank=True)
    pooler_port = models.PositiveIntegerField(null=True, blank=True)

    ssl_mode = models.CharField(
        max_length=20,
        choices=SSLMode.choices,
        default=SSLMode.REQUIRE,
    )

    # Provider-specific identifiers
    provider_project_id = models.CharField(max_length=255, blank=True)
    provider_branch_id = models.CharField(max_length=255, blank=True)

    # Secrets-manager reference for the privileged credentials that run
    # CREATE ROLE / CREATE DATABASE. Never store the credentials themselves.
    admin_secret_reference = models.CharField(max_length=255, blank=True)

    max_tenants = models.PositiveIntegerField(default=100)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
    )

    objects = DatabaseServerQuerySet.as_manager()

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=Q(max_tenants__gt=0),
                name="server_max_tenants_positive",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def runtime_host(self):
        return self.pooler_host or self.host

    @property
    def runtime_port(self):
        return self.pooler_port or self.port