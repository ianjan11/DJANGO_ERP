import hashlib
import json
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class ImportBatch(models.Model):
    """One import session: uploaded file, mapping, test result, execution result."""

    class Status(models.TextChoices):
        UPLOADED = "uploaded", "Uploaded"          # file stored, mapping incomplete
        MAPPED = "mapped", "Mapped"                # mapping valid, not tested
        TESTED = "tested", "Tested - ready"        # dry run passed
        TEST_FAILED = "test_failed", "Test failed"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"
        EXPIRED = "expired", "Expired"

    EDITABLE = (Status.UPLOADED, Status.MAPPED, Status.TESTED,
                Status.TEST_FAILED, Status.FAILED)
    TESTABLE = (Status.MAPPED, Status.TESTED, Status.TEST_FAILED, Status.FAILED)
    TERMINAL = (Status.COMPLETED, Status.CANCELLED, Status.EXPIRED)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        getattr(settings, "COMPANY_MODEL", "core.Company"),
        on_delete=models.CASCADE,
        related_name="import_batches",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="import_batches",
    )
    resource_key = models.CharField(max_length=64)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.UPLOADED, db_index=True
    )

    # Original upload, preserved untouched in private storage
    original_filename = models.CharField(max_length=255)
    file_path = models.CharField(max_length=500, blank=True)
    file_size = models.PositiveIntegerField(default=0)
    file_sha256 = models.CharField(max_length=64)

    headers = models.JSONField(default=list)        # [{"original","normalized"}]
    row_count = models.PositiveIntegerField(default=0)
    warnings = models.JSONField(default=list)

    mapping = models.JSONField(default=dict)        # {target_field: source_header | None}
    test_signature = models.CharField(max_length=64, blank=True)
    test_report = models.JSONField(null=True, blank=True)
    result_report = models.JSONField(null=True, blank=True)
    error_log = models.JSONField(default=list)
    version = models.PositiveIntegerField(default=0)   # bumped on every data/mapping change

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    tested_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()

    # data_exchange/models/import_batch.py  (add to ImportBatch)
    lease_token = models.CharField(max_length=32, blank=True, default="")
    lease_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["company", "resource_key", "-created_at"]),
            models.Index(fields=["status", "expires_at"]),
        ]
        constraints = [
            # Only one running import per company + resource
            models.UniqueConstraint(
                fields=["company", "resource_key"],
                condition=Q(status="running"),
                name="uniq_running_import_per_resource",
            ),

            models.UniqueConstraint(
                fields=["company", "resource_key"],
                condition=models.Q(status="running"),
                name="one_running_import_per_resource",
            )

        ]



    def __str__(self):
        return f"{self.resource_key} import {self.pk} ({self.status})"

    @property
    def is_expired(self):
        return timezone.now() >= self.expires_at

    def signature(self):
        """Fingerprint of file + mapping. A passing test is only valid for this value."""
        payload = json.dumps(
            [self.resource_key, self.file_sha256, self.mapping, self.version], sort_keys=True
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    @property
    def can_execute(self):
        return (
            self.status == self.Status.TESTED
            and self.test_signature == self.signature()
            and not self.is_expired
        )


class ImportBatchLine(models.Model):
    """One spreadsheet row, staged so users can fix data before importing."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        VALID = "valid", "Valid"
        ERROR = "error", "Error"
        EXCLUDED = "excluded", "Excluded"

    batch = models.ForeignKey(ImportBatch, on_delete=models.CASCADE, related_name="lines")
    row_number = models.PositiveIntegerField()          # real sheet row (header = 1)
    source_data = models.JSONField()                    # {file header: original cell} - never modified
    edits = models.JSONField(default=dict)              # {target field: user-corrected value}
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    errors = models.JSONField(default=list)             # [{field, target, message}]
    action = models.CharField(max_length=8, blank=True)  # create | update

    class Meta:
        ordering = ["row_number"]
        constraints = [
            models.UniqueConstraint(fields=["batch", "row_number"], name="uniq_import_line_row"),
        ]
        indexes = [models.Index(fields=["batch", "status", "row_number"])]

    def __str__(self):
        return f"{self.batch_id} row {self.row_number}"