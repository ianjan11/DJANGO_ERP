from django.db import models
from django.db.models import Q

from .base import RegistryModel
from platform_registry.validators import IDENTIFIER_PATTERN, identifier_validator


class TenantDatabase(RegistryModel):

    class Status(models.TextChoices):
        PROVISIONING = "PROVISIONING", "Provisioning"
        ACTIVE = "ACTIVE", "Active"
        MAINTENANCE = "MAINTENANCE", "Maintenance"
        FAILED = "FAILED", "Failed"
        DISABLED = "DISABLED", "Disabled"

    server = models.ForeignKey(
        "platform_registry.DatabaseServer",
        on_delete=models.PROTECT,
        related_name="tenant_databases",
    )

    database_name = models.CharField(
        max_length=63,  # PostgreSQL identifier limit
        validators=[identifier_validator],
    )

    # Dedicated PostgreSQL role with access to this database only.
    db_user = models.CharField(
        max_length=63,
        blank=True,
        validators=[identifier_validator],
    )

    # Reference to this role's credentials in a secrets manager
    secret_reference = models.CharField(max_length=255, blank=True)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PROVISIONING,
        db_index=True,
    )

    schema_version = models.CharField(max_length=50, blank=True)
    last_migrated_at = models.DateTimeField(null=True, blank=True)
    migration_error = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["server", "database_name"],
                name="unique_server_database_name",
            ),
            # Roles are cluster-wide in PostgreSQL, so a role name must be
            # unique per server.
            models.UniqueConstraint(
                fields=["server", "db_user"],
                condition=~Q(db_user=""),
                name="unique_server_db_user",
            ),
            models.CheckConstraint(
                condition=Q(database_name__regex=IDENTIFIER_PATTERN),
                name="tenant_database_name_safe_identifier",
            ),
            models.CheckConstraint(
                condition=Q(db_user="") | Q(db_user__regex=IDENTIFIER_PATTERN),
                name="tenant_db_user_safe_identifier",
            ),
        ]

    def __str__(self):
        return f"{self.server.name}/{self.database_name}"

    @property
    def alias(self):
        """Django connection alias. Derived from the primary key so it is
        stable, unique, and independent of the account's code."""
        return f"tenant_{self.id.hex}"