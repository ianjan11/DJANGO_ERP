from django.db import models
from django.db.models import Q
from django.utils import timezone
from .base import RegistryModel


class ProvisioningJob(RegistryModel):

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        RUNNING = "RUNNING", "Running"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"

    class Step(models.TextChoices):
        # Definition order IS execution order (see next_step()).
        # The account row already exists when a job is created, so there is
        # no ACCOUNT_CREATED step. Overall completion lives in Status only.
        SERVER_SELECTION = "SERVER_SELECTION", "Selecting Server"
        ROLE_CREATION = "ROLE_CREATION", "Creating Database Role"
        DATABASE_CREATION = "DATABASE_CREATION", "Database Creation"
        SECRET_STORAGE = "SECRET_STORAGE", "Storing Credentials"
        DATABASE_CONFIGURATION = "DATABASE_CONFIGURATION", "Database Configuration"
        MIGRATIONS = "MIGRATIONS", "Running Migrations"
        ADMIN_CREATION = "ADMIN_CREATION", "Creating Administrator"
        INITIALIZATION = "INITIALIZATION", "Initializing Tenant"
        ACTIVATION = "ACTIVATION", "Activating Account"

    ACTIVE_STATUSES = (Status.PENDING, Status.RUNNING)

    account = models.ForeignKey(
        "platform_registry.AccountRegistry",
        on_delete=models.PROTECT,
        related_name="provisioning_jobs",
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )

    # The step currently running, or the next one to run when resuming.
    current_step = models.CharField(
        max_length=40,
        choices=Step.choices,
        default=Step.SERVER_SELECTION,
    )

    attempts = models.PositiveIntegerField(default=0)
    error_message = models.TextField(blank=True)

    # Lease so a crashed worker's job can be detected and resumed.
    locked_by = models.CharField(max_length=255, blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)

    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["status", "created_at"],
                name="provision_status_created_idx",
            ),
            models.Index(
                fields=["status", "lease_expires_at"],
                name="provision_status_lease_idx",
            ),
        ]
        constraints = [
            # Only one in-flight job per account (double clicks, retried
            # webhooks). Failed or completed jobs do not block a new one.
            models.UniqueConstraint(
                fields=["account"],
                condition=Q(status__in=["PENDING", "RUNNING"]),
                name="one_active_job_per_account",
            ),
        ]

    def __str__(self):
        return f"{self.account.account_code} - {self.status}"

    @property
    def lease_expired(self):
        return (
            self.status == self.Status.RUNNING
            and self.lease_expires_at is not None
            and self.lease_expires_at < timezone.now()
        )

    def next_step(self):
        """Step after current_step, or None if current_step is the last."""
        steps = self.Step.values
        index = steps.index(self.current_step)
        return steps[index + 1] if index + 1 < len(steps) else None


class ProvisioningStepLog(RegistryModel):
    """One row per attempt at one step, for audit and debugging."""

    class Outcome(models.TextChoices):
        RUNNING = "RUNNING", "Running"
        SUCCEEDED = "SUCCEEDED", "Succeeded"
        FAILED = "FAILED", "Failed"
        SKIPPED = "SKIPPED", "Skipped (already done)"

    job = models.ForeignKey(
        "platform_registry.ProvisioningJob",
        on_delete=models.CASCADE,
        related_name="step_logs",
    )
    step = models.CharField(max_length=40, choices=ProvisioningJob.Step.choices)
    attempt = models.PositiveIntegerField(default=1)
    outcome = models.CharField(
        max_length=20,
        choices=Outcome.choices,
        default=Outcome.RUNNING,
    )
    error_message = models.TextField(blank=True)

    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["started_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["job", "step", "attempt"],
                name="unique_job_step_attempt",
            ),
        ]

    def __str__(self):
        return f"{self.job_id} {self.step} #{self.attempt} {self.outcome}"