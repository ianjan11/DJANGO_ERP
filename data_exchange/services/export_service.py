import json
import logging
import re
import uuid
from pathlib import Path

import tablib
from django.core import signing
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone

from core.utils import htmx_error
from data_exchange.exceptions import ExportError

logger = logging.getLogger(__name__)


class ExportService:

    FORMATS = {
        "csv": {
            "content_type": "text/csv; charset=utf-8",
            "extension": "csv",
        },
        "xlsx": {
            "content_type": (
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            "extension": "xlsx",
        },
    }

    TOKEN_SALT = "data_exchange.export"
    TOKEN_MAX_AGE = 600          # download link lifetime (seconds)
    PURGE_AGE = 900              # must be > TOKEN_MAX_AGE
    MAX_ROWS = 5000
    EXPORT_DIR = "data_exchange/exports/"
    STORAGE_ALIAS = "exports"

    _FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")
    _NUMBER_RE = re.compile(r"^[+-]?\d+(\.\d+)?$")

    def __init__(self, request):
        self.request = request
        self.company = request.company
        self.user = request.user

    # ── storage ────────────────────────────────────────────────────────────

    @classmethod
    def get_storage(cls):
        return storages[cls.STORAGE_ALIAS]

    # ── CSV / spreadsheet formula injection protection ─────────────────────

    @classmethod
    def _neutralize(cls, value):
        """
        Prefix text that a spreadsheet could interpret as a formula.
        Plain numbers such as "-5.00" are left alone.
        """
        if (
            isinstance(value, str)
            and value.startswith(cls._FORMULA_PREFIXES)
            and not cls._NUMBER_RE.match(value)
        ):
            return "'" + value
        return value

    @classmethod
    def _sanitize(cls, dataset):
        clean = tablib.Dataset(headers=dataset.headers)
        for i in range(len(dataset)):
            clean.append([cls._neutralize(v) for v in dataset[i]])
        return clean

    # ── cleanup ────────────────────────────────────────────────────────────

    @classmethod
    def purge_expired(cls, max_age=None):
        """Run every few minutes from cron / Celery beat."""
        max_age = cls.PURGE_AGE if max_age is None else max_age
        storage = cls.get_storage()
        try:
            _, files = storage.listdir(cls.EXPORT_DIR)
        except FileNotFoundError:
            return

        cutoff = timezone.now().timestamp() - max_age
        for name in files:
            path = f"{cls.EXPORT_DIR}{name}"
            if storage.get_modified_time(path).timestamp() < cutoff:
                storage.delete(path)



    # ── generation ─────────────────────────────────────────────────────────

    def _save_dataset(
        self,
        dataset,
        filename,
        resource_key,
        file_format="xlsx",
        operation="export",
    ):
        file_format = (file_format or "").lower()
        format_config = self.FORMATS.get(file_format)

        if not format_config:
            raise ExportError("Unsupported export format.")

        if operation not in {"export", "import_template"}:
            raise ExportError("Invalid export operation.")

        dataset = self._sanitize(dataset)
        content = dataset.export(file_format)

        if isinstance(content, str):
            content = content.encode("utf-8-sig")

        timestamp = timezone.now().strftime("%Y%m%d")
        extension = format_config["extension"]
        download_filename = (
            f"{Path(filename).stem}_{timestamp}.{extension}"
        )

        saved_path = self.get_storage().save(
            f"{self.EXPORT_DIR}{uuid.uuid4().hex}.{extension}",
            ContentFile(content),
        )

        token = signing.dumps(
            {
                "path": saved_path,
                "filename": download_filename,
                "format": file_format,
                "resource_key": resource_key,
                "company_id": str(self.company.pk),
                "user_id": str(self.user.pk),
                "operation": operation,
            },
            salt=self.TOKEN_SALT,
        )

        logger.info(
            "Export generated | company=%s | user=%s | resource=%s | "
            "operation=%s | rows=%s | format=%s | columns=%s",
            self.company.pk,
            self.user.pk,
            resource_key,
            operation,
            len(dataset),
            file_format,
            list(dataset.headers or []),
        )

        return reverse(
            "data_exchange:export_download",
            kwargs={"token": token},
        )

    def generate(
        self,
        resource,
        queryset,
        filename,
        resource_key,
        file_format="xlsx",
    ):
        queryset = queryset.filter(company=self.company)

        row_count = queryset.count()

        if row_count == 0:
            raise ExportError("There are no rows to export.")

        if row_count > self.MAX_ROWS:
            raise ExportError(
                f"Export is limited to {self.MAX_ROWS} rows."
            )

        dataset = resource.export(queryset)

        return self._save_dataset(
            dataset=dataset,
            filename=filename,
            resource_key=resource_key,
            file_format=file_format,
            operation="export",
        )

    def generate_dataset(
        self,
        dataset,
        filename,
        resource_key,
        file_format="xlsx",
        operation="import_template",
    ):
        if not dataset.headers:
            raise ExportError("The template has no columns.")

        return self._save_dataset(
            dataset=dataset,
            filename=filename,
            resource_key=resource_key,
            file_format=file_format,
            operation=operation,
        )

    def export(
        self,
        resource,
        queryset,
        filename,
        resource_key,
        file_format="xlsx",
    ):
        try:
            download_url = self.generate(
                resource=resource,
                queryset=queryset,
                filename=filename,
                resource_key=resource_key,
                file_format=file_format,
            )

            return self._success_response(download_url)

        except ExportError as e:
            return htmx_error(self.request, str(e))

        except Exception:
            logger.exception(
                "Export failed | company=%s | user=%s | resource=%s",
                self.company.pk,
                self.user.pk,
                resource_key,
            )
            return htmx_error(self.request, "Failed to generate export.")

    def export_dataset(
        self,
        dataset,
        filename,
        resource_key,
        file_format="xlsx",
        operation="import_template",
    ):
        try:
            download_url = self.generate_dataset(
                dataset=dataset,
                filename=filename,
                resource_key=resource_key,
                file_format=file_format,
                operation=operation,
            )

            return self._success_response(
                download_url,
                message="Import template generated successfully.",
            )

        except ExportError as e:
            return htmx_error(self.request, str(e))

        except Exception:
            logger.exception(
                "Template generation failed | company=%s | user=%s | "
                "resource=%s",
                self.company.pk,
                self.user.pk,
                resource_key,
            )
            return htmx_error(
                self.request,
                "Failed to generate import template.",
            )

    @staticmethod
    def _success_response(download_url, message="Export successful."):
        response = HttpResponse(status=204)
        response["HX-Trigger"] = json.dumps({
            "showNotification": {
                "message": message,
                "level": "success",
            },
            "ExportResponse": {"url": download_url},
        })
        return response
