from django.db import models
from django.db.models import Q

from .base import RegistryModel
from platform_registry.validators import account_code_validator


class AccountRegistry(RegistryModel):

    class Status(models.TextChoices):
        PROVISIONING = "PROVISIONING", "Provisioning"
        ACTIVE = "ACTIVE", "Active"
        SUSPENDED = "SUSPENDED", "Suspended"
        CLOSED = "CLOSED", "Closed"

    class Plan(models.TextChoices):
        TRIAL = "TRIAL", "Trial"
        STANDARD = "STANDARD", "Standard"
        ENTERPRISE = "ENTERPRISE", "Enterprise"

    account_code = models.CharField(
        max_length=30,
        unique=True,
        validators=[account_code_validator],
    )

    name = models.CharField(max_length=255)

    database = models.OneToOneField(
        "platform_registry.TenantDatabase",
        on_delete=models.PROTECT,
        related_name="account",
        null=True,
        blank=True,
    )

    plan = models.CharField(
        max_length=20,
        choices=Plan.choices,
        default=Plan.TRIAL,
    )
    region = models.CharField(max_length=50, blank=True)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PROVISIONING,
        db_index=True,
    )

    # Soft close: keep the row (and audit trail) after the account is closed.
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # An ACTIVE account must always have a database attached.
            models.CheckConstraint(
                condition=~Q(status="ACTIVE") | Q(database__isnull=False),
                name="active_account_requires_database",
            ),
        ]

    def __str__(self):
        return f"{self.account_code} - {self.name}"

    @property
    def is_deleted(self):
        return self.deleted_at is not None