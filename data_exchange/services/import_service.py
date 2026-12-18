"""Central coordinator of the import lifecycle:
upload -> map -> test (dry run) -> confirm -> execute -> report."""
import hashlib
import io
import zipfile
import logging
import uuid
from datetime import timedelta
from pathlib import Path

import tablib
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone

from core.utils.company_roles import has_company_permission
from data_exchange.importers.mapping_engine import MappingEngine, MappingError, clean_cell
from data_exchange.models.import_batch import ImportBatch, ImportBatchLine
from data_exchange.registry import RESOURCE_REGISTRY
from data_exchange.utils.normalize_header import normalize_header

logger = logging.getLogger(__name__)

ALLOWED_IMPORT_EXTENSIONS = {".csv", ".xlsx"}
MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 5000
LINES_PER_PAGE = 50
MAX_CELL_LENGTH = 1000
MAX_HEADER_LENGTH = 200
MAX_COLUMNS = 100
# ── XLSX archive limits (checked BEFORE any parser touches the file) ──
MAX_XLSX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024   # whole archive, inflated
MAX_XLSX_MEMBER_BYTES = 30 * 1024 * 1024         # any single part
MAX_XLSX_MEMBERS = 200
MAX_XLSX_RATIO = 100                             # inflated / compressed, per part
MAX_WORKSHEETS = 3
# ── execution lease ──
LEASE_SECONDS = 600
BATCH_TTL = timedelta(hours=24)
RUNNING_STALE_AFTER = timedelta(minutes=30)
HISTORY_RETENTION = timedelta(days=90)
STORAGE_DIR = "data_exchange/imports"
STORAGE_ALIAS = "imports"


class ImportServiceError(ValueError):
    """Safe-to-display error."""


class LeaseLostError(ImportServiceError):
    """This worker no longer owns the batch; it must not write or finish it."""





class ImportService:



    def __init__(self, request):
        self.request = request
        self.company = request.company
        self.user = request.user
        self.engine = MappingEngine()
        self.storage = self.get_storage()

    # ═════════════ registry / authorisation ═════════════
    def _config(self, resource_key):
        config = RESOURCE_REGISTRY.get(resource_key)
        if config is None:
            raise ImportServiceError(f"Unknown resource: {resource_key}")
        if config.get("importer") is None or config.get("resource") is None:
            raise ImportServiceError(f"Import is not configured for: {resource_key}")
        perm = config.get("import_permission")
        if not has_company_permission(self.user, company=self.company, permission=perm):
            raise ImportServiceError("You do not have permission to import this data.")
        return config


    @classmethod
    def get_storage(cls):
        return storages[STORAGE_ALIAS]



    def _build(self, resource_key):
        config = self._config(resource_key)
        resource = config["resource"](company=self.company)
        return resource, config["importer"](self.request, resource)

    def remove_blank_rows(self, dataset):
        cleaned = tablib.Dataset(headers=dataset.headers)
        for row in dataset:
            if not any(
                    value is not None and str(value).strip()
                    for value in row
            ):
                continue
            cleaned.append(row)
        return cleaned

    # ═════════════ file handling ═════════════
    def read_upload(self, uploaded_file):
        if uploaded_file is None:
            raise ImportServiceError("Choose a file to upload.")
        ext = Path(uploaded_file.name).suffix.lower()
        if ext not in ALLOWED_IMPORT_EXTENSIONS:
            raise ImportServiceError("Only .csv and .xlsx files are supported.")
        if uploaded_file.size > MAX_IMPORT_BYTES:
            raise ImportServiceError("File size must not exceed 5 MB.")

        raw = uploaded_file.read(MAX_IMPORT_BYTES + 1)
        if not raw:
            raise ImportServiceError("The uploaded file is empty.")
        if len(raw) > MAX_IMPORT_BYTES:
            raise ImportServiceError("File size must not exceed 5 MB.")
        # content must match the extension
        if ext == ".xlsx":
            if not raw.startswith(b"PK\x03\x04"):
                raise ImportServiceError("The file is not a valid .xlsx workbook.")
            self._inspect_xlsx(raw)
        if ext == ".csv" and b"\x00" in raw[:8192]:
            raise ImportServiceError("The file is not a valid text CSV.")
        return ext, raw



    @staticmethod
    def _inspect_xlsx(raw):
        """Reject zip bombs and oversized workbooks from the archive directory,
        without inflating anything."""
        try:
            archive = zipfile.ZipFile(io.BytesIO(raw))
            infos = archive.infolist()
        except zipfile.BadZipFile:
            raise ImportServiceError("The file is not a valid .xlsx workbook.")
        if len(infos) > MAX_XLSX_MEMBERS:
            raise ImportServiceError("The workbook contains too many internal parts.")
        total = sheets = 0
        names = set()
        for info in infos:
            name = info.filename
            if name.startswith("/") or ".." in name.split("/") or name in names:
                raise ImportServiceError("The workbook structure is not valid.")
            names.add(name)
            if info.flag_bits & 0x1:
                raise ImportServiceError("Encrypted workbooks are not supported.")
            if info.file_size > MAX_XLSX_MEMBER_BYTES:
                raise ImportServiceError("The workbook is too large once unpacked.")
            if info.file_size > 1024 * 1024 and info.file_size / max(info.compress_size, 1) > MAX_XLSX_RATIO:
                raise ImportServiceError("The workbook has a suspicious compression ratio.")
            total += info.file_size
            if total > MAX_XLSX_UNCOMPRESSED_BYTES:
                raise ImportServiceError("The workbook is too large once unpacked.")
            if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                sheets += 1
        if "xl/workbook.xml" not in names:
            raise ImportServiceError("The file is not a valid .xlsx workbook.")
        if sheets > MAX_WORKSHEETS:
            raise ImportServiceError(f"The workbook has more than {MAX_WORKSHEETS} worksheets.")

    def load_dataset(self, raw, ext):
        """Parse bytes -> (dataset, warnings). Never mutates the stored original."""
        try:
            dataset = tablib.Dataset()
            if ext == ".csv":
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError as exc:
                    raise ImportServiceError("CSV file must be UTF-8 encoded.") from exc
                dataset.load(text, format="csv")
            else:
                dataset.load(io.BytesIO(raw), format="xlsx")
        except ImportServiceError:
            raise
        except Exception as exc:
            logger.warning("Import parse failed: %s", exc)
            raise ImportServiceError("The file could not be read. Check that it is a valid spreadsheet.")

        if not dataset.headers:
            raise ImportServiceError("The uploaded file has no header row.")
        if len(dataset.headers) > MAX_COLUMNS:
            raise ImportServiceError(f"The file has more than {MAX_COLUMNS} columns.")

        dataset = self.remove_blank_rows(dataset)

        if len(dataset) > MAX_IMPORT_ROWS:
            raise ImportServiceError(f"The file has more than {MAX_IMPORT_ROWS} rows.")

        # Drop trailing fully-blank columns (common in Excel) and warn about them.
        warnings, keep = [], []
        for i, header in enumerate(dataset.headers):
            blank_header = clean_cell(header) == ""
            blank_column = all(clean_cell(dataset[r][i]) == "" for r in range(len(dataset)))
            if blank_header and blank_column:
                warnings.append(f"Blank column {i + 1} was ignored.")
            else:
                keep.append(i)
        if len(keep) != len(dataset.headers):
            trimmed = tablib.Dataset(headers=[clean_cell(dataset.headers[i]) for i in keep])
            for r in range(len(dataset)):
                trimmed.append([dataset[r][i] for i in keep])
            dataset = trimmed
        else:
            dataset.headers = [clean_cell(h) for h in dataset.headers]
        return dataset, warnings

    def inspect_headers(self, dataset):
        headers = list(dataset.headers or [])
        if not headers:
            raise ImportServiceError("No column headers found.")
        if any(len(clean_cell(h)) > MAX_HEADER_LENGTH for h in headers):
            raise ImportServiceError(f"Column headers must be at most {MAX_HEADER_LENGTH} characters.")
        normalized = [normalize_header(h) for h in headers]
        if any(not n for n in normalized):
            raise ImportServiceError("The spreadsheet contains an empty column header.")
        seen = set()
        for original, norm in zip(headers, normalized):
            if norm in seen:
                raise ImportServiceError(
                    f"The spreadsheet contains duplicate column headers ('{original}')."
                )
            seen.add(norm)
        return {
            "headers": [{"original": o, "normalized": n} for o, n in zip(headers, normalized)],
            "row_count": len(dataset),
            "column_count": len(headers),
        }

    # ═════════════ batch access ═════════════
    def get_batch(self, batch_id, for_update=False):
        qs = ImportBatch.objects.filter(company=self.company, created_by=self.user)
        if for_update:
            qs = qs.select_for_update()
        try:
            batch = qs.get(pk=batch_id)
        except (ImportBatch.DoesNotExist, ValidationError, ValueError):
            raise ImportServiceError("Import session not found.")
        self._config(batch.resource_key)  # re-check permission
        if batch.is_expired and batch.status not in ImportBatch.TERMINAL + (ImportBatch.Status.RUNNING,):
            with transaction.atomic():
                self._discard_file(batch)
                batch.status = ImportBatch.Status.EXPIRED
                batch.save(update_fields=["status", "file_path", "updated_at"])
        if batch.status == ImportBatch.Status.EXPIRED:
            raise ImportServiceError("This import session has expired. Please upload the file again.")
        return batch

    @classmethod
    def _discard_file(cls, batch):
        """Forget the file now; delete it only once the surrounding transaction
        commits, so a rollback never loses a file the batch still points at."""
        path, batch.file_path = batch.file_path, ""
        if path:
            transaction.on_commit(lambda: cls._delete_file(path))

    @classmethod
    def _delete_file(cls, path):
        try:
            cls.get_storage().delete(path)
        except Exception:
            logger.exception("Could not delete import file | path=%s", path)

    # ═════════════ 1. upload ═════════════
    def upload(self, uploaded_file, resource_key):
        resource, importer = self._build(resource_key)
        ext, raw = self.read_upload(uploaded_file)
        dataset, warnings = self.load_dataset(raw, ext)
        inspection = self.inspect_headers(dataset)
        suggestion = importer.map_fields(inspection["headers"])

        names = [h["original"] for h in inspection["headers"]]
        staged = []
        for pos in range(len(dataset)):
            cells = [clean_cell(c) for c in dataset[pos]]
            if any(len(c) > MAX_CELL_LENGTH for c in cells):
                raise ImportServiceError(
                    f"Row {pos + 2}: a cell is longer than {MAX_CELL_LENGTH} characters."
                )
            if any(cells):                                  # skip fully blank rows
                staged.append((pos + 2, dict(zip(names, cells))))
        if not staged:
            raise ImportServiceError("The file contains no data rows.")

        path = self.storage.save(
            f"{STORAGE_DIR}/{self.company.pk}/{uuid.uuid4().hex}{ext}", ContentFile(raw)
        )
        try:
            with transaction.atomic():
                batch = ImportBatch.objects.create(
                    company=self.company,
                    created_by=self.user,
                    resource_key=resource_key,
                    status=(ImportBatch.Status.MAPPED if suggestion["can_continue"]
                            else ImportBatch.Status.UPLOADED),
                    original_filename=Path(uploaded_file.name).name[:255],
                    file_path=path,
                    file_size=len(raw),
                    file_sha256=hashlib.sha256(raw).hexdigest(),
                    headers=inspection["headers"],
                    row_count=len(staged),
                    warnings=warnings,
                    mapping=self.engine.sources_from(suggestion),
                    expires_at=timezone.now() + BATCH_TTL,
                )
                ImportBatchLine.objects.bulk_create(
                    [ImportBatchLine(batch=batch, row_number=n, source_data=d) for n, d in staged],
                    batch_size=500,
                )
                if suggestion["can_continue"]:
                    self._prepare(batch, importer)          # show row errors immediately
        except Exception:
            self.storage.delete(path)
            raise

        logger.info(
            "Import uploaded | company=%s | user=%s | resource=%s | batch=%s | rows=%s",
            self.company.pk, self.user.pk, resource_key, batch.pk, batch.row_count,
        )
        return batch

    # ═════════════ 2. mapping ═════════════
    def save_mapping(self, batch_id, mapping):
        with transaction.atomic():
            batch = self.get_batch(batch_id, for_update=True)
            if batch.status not in ImportBatch.EDITABLE:
                raise ImportServiceError("This import can no longer be changed.")
            _, importer = self._build(batch.resource_key)
            batch.mapping = importer.validate_mapping(mapping, batch.headers)   # raises MappingError
            self._touch(batch, importer)
        return batch

    # ═════════════ 2b. data editing (staged lines) ═════════════
    def _mapped_targets(self, batch):
        return [t for t, src in batch.mapping.items() if src]

    def _effective(self, batch, line, targets):
        """Mapped source values with the user's edits laid over them."""
        return {
            t: line.edits[t] if t in line.edits else line.source_data.get(batch.mapping[t], "")
            for t in targets
        }

    def _prepare(self, batch, importer):
        """Validate every included line, persist per-row status, return PreparedImport."""
        targets = self._mapped_targets(batch)
        lines = list(batch.lines.exclude(status=ImportBatchLine.Status.EXCLUDED))
        rows = [(l.row_number, self._effective(batch, l, targets)) for l in lines]
        prepared = importer.prepare(targets, rows)

        changed = []
        for line in lines:
            res = prepared.row_results[line.row_number]
            status = ImportBatchLine.Status.ERROR if res["errors"] else ImportBatchLine.Status.VALID
            if (line.status, line.errors, line.action) != (status, res["errors"], res["action"]):
                line.status, line.errors, line.action = status, res["errors"], res["action"]
                changed.append(line)
        if changed:
            ImportBatchLine.objects.bulk_update(changed, ["status", "errors", "action"], batch_size=500)
        return prepared

    def _touch(self, batch, importer):
        """Any change to data or mapping invalidates the previous test."""
        batch.version += 1
        batch.status = ImportBatch.Status.MAPPED
        batch.test_signature = ""
        batch.test_report = None
        batch.save(update_fields=["mapping", "version", "status", "test_signature",
                                  "test_report", "updated_at"])
        self._prepare(batch, importer)

    def _mutate(self, batch_id, change):
        """Locked read-modify-write of staged data. `change(batch)` edits lines."""
        with transaction.atomic():
            batch = self.get_batch(batch_id, for_update=True)
            if batch.status not in ImportBatch.EDITABLE or batch.status == ImportBatch.Status.UPLOADED:
                raise ImportServiceError("The data can't be edited in the current state.")
            _, importer = self._build(batch.resource_key)
            change(batch)
            self._touch(batch, importer)
        return batch

    def _line(self, batch, line_id):
        try:
            return batch.lines.select_for_update().get(pk=line_id)
        except (ImportBatchLine.DoesNotExist, ValueError, ValidationError):
            raise ImportServiceError("Row not found.")

    def edit_line(self, batch_id, line_id, field, value):
        value = clean_cell(value)
        if len(value) > MAX_CELL_LENGTH:
            raise ImportServiceError(f"Values must be at most {MAX_CELL_LENGTH} characters.")

        def change(batch):
            if field not in self._mapped_targets(batch):
                raise ImportServiceError("That field is not part of the mapping.")
            line = self._line(batch, line_id)
            if line.status == ImportBatchLine.Status.EXCLUDED:
                raise ImportServiceError("Include the row before editing it.")
            edits = dict(line.edits)
            if value == line.source_data.get(batch.mapping[field], ""):
                edits.pop(field, None)                       # back to original
            else:
                edits[field] = value
            line.edits = edits
            line.save(update_fields=["edits"])

        return self._mutate(batch_id, change)

    def reset_line(self, batch_id, line_id):
        def change(batch):
            line = self._line(batch, line_id)
            line.edits = {}
            line.save(update_fields=["edits"])
        return self._mutate(batch_id, change)

    def exclude_line(self, batch_id, line_id):
        def change(batch):
            line = self._line(batch, line_id)
            line.status, line.errors = ImportBatchLine.Status.EXCLUDED, []
            line.save(update_fields=["status", "errors"])
        return self._mutate(batch_id, change)

    def include_line(self, batch_id, line_id):
        def change(batch):
            line = self._line(batch, line_id)
            line.status = ImportBatchLine.Status.PENDING
            line.save(update_fields=["status"])
        return self._mutate(batch_id, change)

    def exclude_error_lines(self, batch_id):
        def change(batch):
            batch.lines.filter(status=ImportBatchLine.Status.ERROR).update(
                status=ImportBatchLine.Status.EXCLUDED, errors=[])
        return self._mutate(batch_id, change)

    def error_report(self, batch_id):
        """(header, rows) for a downloadable list of failing rows."""
        batch = self.get_batch(batch_id)
        _, importer = self._build(batch.resource_key)
        fields = importer.get_fields()
        targets = self._mapped_targets(batch)
        header = ["Row", "Problems"] + [fields[t]["label"] for t in targets]
        rows = []
        for line in batch.lines.filter(status=ImportBatchLine.Status.ERROR):
            values = self._effective(batch, line, targets)
            problems = "; ".join(
                (f"{e['field']}: " if e.get("field") else "") + e["message"] for e in line.errors)
            rows.append([line.row_number, problems] + [values[t] for t in targets])
        return header, rows

    # ═════════════ 3. test (dry run) ═════════════
    def test(self, batch_id):
        batch = self.get_batch(batch_id)
        if batch.status not in ImportBatch.TESTABLE:
            raise ImportServiceError("This import cannot be tested in its current state.")
        _, importer = self._build(batch.resource_key)
        batch.mapping = importer.validate_mapping(batch.mapping, batch.headers)

        report = self._validate_and_simulate(batch, importer)
        batch.test_report = report
        batch.tested_at = timezone.now()
        if report["ok"]:
            batch.status = ImportBatch.Status.TESTED
            batch.test_signature = batch.signature()
        else:
            batch.status = ImportBatch.Status.TEST_FAILED
            batch.test_signature = ""
        batch.save(update_fields=["mapping", "test_report", "tested_at", "status",
                                  "test_signature", "updated_at"])
        return batch

    def _validate_and_simulate(self, batch, importer):
        prepared = self._prepare(batch, importer)
        excluded = batch.lines.filter(status=ImportBatchLine.Status.EXCLUDED).count()
        warnings = prepared.warnings + list(batch.warnings)
        if excluded:
            warnings.append(f"{excluded} row(s) are excluded and will not be imported.")
        report = {
            "ok": False,
            "totals": {"new": 0, "update": 0, "skip": 0, "error": 0, "invalid": 0},
            "errors": list(prepared.errors),
            "error_count": len(prepared.errors),
            "warnings": warnings,
        }
        if prepared.ok:                         # don't simulate rows that already failed
            sim = importer.simulate(prepared)
            report.update(ok=sim["ok"], totals=sim["totals"], errors=sim["errors"],
                          error_count=sim["error_count"])
            if not sim["ok"]:
                self._attach_run_errors(batch, sim["errors"])
        # Row errors are shown on their rows; only file-level ones stay in the report.
        report["general_errors"] = [e for e in report["errors"] if not e.get("row")]
        return report

    def _attach_run_errors(self, batch, errors):
        """Dry-run failures (database / resource errors) become row errors, so the
        user fixes them in the Review data table like any other error."""
        targets = set(self._mapped_targets(batch))
        by_row = {}
        for e in errors:
            if e.get("row"):
                target = e.get("field") if e.get("field") in targets else ""
                by_row.setdefault(e["row"], []).append(
                    {"field": e.get("field", ""), "target": target, "message": e["message"]})
        if not by_row:
            return
        lines = list(batch.lines.filter(row_number__in=by_row)
                     .exclude(status=ImportBatchLine.Status.EXCLUDED))
        for line in lines:
            line.errors = list(line.errors) + by_row[line.row_number]
            line.status = ImportBatchLine.Status.ERROR
        ImportBatchLine.objects.bulk_update(lines, ["status", "errors"], batch_size=500)

    # ═════════════ 4. execute ═════════════
    @staticmethod
    def _stale_q(now):
        """Lease expired, or (legacy rows without a lease) started too long ago."""
        return Q(lease_expires_at__lt=now) | Q(
            lease_expires_at__isnull=True, started_at__lt=now - RUNNING_STALE_AFTER
        )

    def _heartbeat(self, batch, token):
        """Extend the lease; raises LeaseLostError if another worker took over."""
        now = timezone.now()
        owned = ImportBatch.objects.filter(
            pk=batch.pk, status=ImportBatch.Status.RUNNING, lease_token=token
        ).update(lease_expires_at=now + timedelta(seconds=LEASE_SECONDS), updated_at=now)
        if not owned:
            raise LeaseLostError("This import is no longer owned by this worker; nothing was saved.")

    def execute(self, batch_id, confirmed=False):
        """
        Transaction contract
          1. claim   - short atomic block: row lock, status RUNNING, lease token
          2. validate- mapping + rows re-checked; outside the write transaction
          3. write   - ONE atomic block around importer.execute(); any failure,
                       a not-ok result, or a lost lease rolls the whole import back
          4. finish  - compare-and-set on the lease token, then commit; staged
                       rows are deleted and the upload removed only after commit
        """
        if not confirmed:
            raise ImportServiceError("Please confirm the import before continuing.")

        self._release_stale_runs(batch_id)
        token = uuid.uuid4().hex

        with transaction.atomic():
            batch = self.get_batch(batch_id, for_update=True)
            if batch.status == ImportBatch.Status.RUNNING:
                raise ImportServiceError("This import is already running.")
            if batch.status == ImportBatch.Status.COMPLETED:
                raise ImportServiceError("This import has already been completed.")
            if not batch.can_execute:
                raise ImportServiceError(
                    "Run a successful test with the current mapping before importing."
                )
            now = timezone.now()
            batch.status = ImportBatch.Status.RUNNING
            batch.started_at = now
            batch.lease_token = token
            batch.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
            batch.save(update_fields=["status", "started_at", "lease_token",
                                      "lease_expires_at", "updated_at"])

        _, importer = self._build(batch.resource_key)
        try:
            # Mapping may be stale (permissions changed since the test): re-validate.
            batch.mapping = importer.validate_mapping(batch.mapping, batch.headers)
            self._heartbeat(batch, token)

            prepared = self._prepare(batch, importer)
            if not prepared.ok:
                return self._finish(batch, ImportBatch.Status.TEST_FAILED, {
                    "ok": False, "errors": prepared.errors, "error_count": len(prepared.errors),
                    "totals": {}, "warnings": ["Validation failed on re-check; nothing was imported."],
                }, test=True, token=token)

            self._heartbeat(batch, token)
            with transaction.atomic():
                result = importer.execute(prepared)
                self._heartbeat(batch, token)          # lost lease => raise => rollback
                if not result["ok"]:
                    transaction.set_rollback(True)     # explicit: nothing is kept

            result["warnings"] = prepared.warnings
            result["file"] = batch.original_filename
            status = ImportBatch.Status.COMPLETED if result["ok"] else ImportBatch.Status.FAILED
            return self._finish(batch, status, result, token=token)

        except LeaseLostError:
            logger.error("Import lease lost | company=%s | batch=%s", self.company.pk, batch.pk)
            raise
        except MappingError as exc:
            return self._finish(batch, ImportBatch.Status.TEST_FAILED, {
                "ok": False, "errors": [{"row": 0, "field": "", "message": m} for m in exc.errors],
                "error_count": len(exc.errors), "totals": {},
                "warnings": ["The column mapping is no longer valid; nothing was imported."],
            }, test=True, token=token)
        except Exception as exc:
            logger.exception("Import execution failed | company=%s | batch=%s", self.company.pk, batch.pk)
            batch.error_log = (batch.error_log or []) + [
                {"at": timezone.now().isoformat(), "error": type(exc).__name__}
            ]
            return self._finish(batch, ImportBatch.Status.FAILED, {
                "ok": False, "totals": {}, "error_count": 1,
                "errors": [{"row": 0, "field": "", "message": "Unexpected error; nothing was imported."}],
            }, token=token)

    def _finish(self, batch, status, report, test=False, token=None):
        with transaction.atomic():
            if token is not None and not ImportBatch.objects.select_for_update().filter(
                pk=batch.pk, status=ImportBatch.Status.RUNNING, lease_token=token
            ).exists():
                raise LeaseLostError("This import is no longer owned by this worker.")
            batch.status = status
            batch.finished_at = timezone.now()
            batch.lease_token = ""
            batch.lease_expires_at = None
            if test:
                batch.test_report = report
                batch.test_signature = ""
            else:
                batch.result_report = report
            if report.get("errors"):
                batch.error_log = (batch.error_log or []) + report["errors"][:100]
            if status == ImportBatch.Status.COMPLETED:
                self._discard_file(batch)          # deleted after commit
                batch.lines.all().delete()         # staged business data
            batch.save()
        logger.info("Import finished | batch=%s | status=%s | totals=%s",
                    batch.pk, status, report.get("totals"))
        return batch

    def _release_stale_runs(self, batch_id):
        """Release THIS batch only, and only if its lease has really expired."""
        now = timezone.now()
        try:
            ImportBatch.objects.filter(
                pk=batch_id, company=self.company, status=ImportBatch.Status.RUNNING
            ).filter(self._stale_q(now)).update(
                status=ImportBatch.Status.FAILED, finished_at=now,
                lease_token="", lease_expires_at=None,
            )
        except (ValidationError, ValueError):
            return

    # ═════════════ cancel ═════════════
    def cancel(self, batch_id):
        batch = self.get_batch(batch_id)
        if batch.status in (ImportBatch.Status.RUNNING, ImportBatch.Status.COMPLETED):
            raise ImportServiceError("This import can no longer be cancelled.")
        with transaction.atomic():
            self._discard_file(batch)
            batch.lines.all().delete()
            batch.status = ImportBatch.Status.CANCELLED
            batch.save(update_fields=["status", "file_path", "updated_at"])
        return batch

    # ═════════════ UI context ═════════════
    def describe(self, batch, view_filter=None, page=1):
        _, importer = self._build(batch.resource_key)
        suggestion = importer.map_fields(batch.headers)
        fields = []
        for name, meta in suggestion["fields"].items():
            fields.append({
                "target": name, "label": meta["label"], "type": meta["type"],
                "required": meta["required"], "suggested": meta["source"],
                "current": batch.mapping.get(name), "confidence": meta["confidence"],
                "level": meta["confidence_level"], "status": meta["status"],
                "alternatives": meta["alternatives"],
            })
        S = ImportBatch.Status
        ctx = {
            "batch": batch,
            "test_report": batch.test_report,
            "result_report": batch.result_report,
            "can_edit": batch.status in ImportBatch.EDITABLE,
            "can_execute": batch.can_execute,
            "finished": batch.status in (S.COMPLETED, S.CANCELLED),
            "ui": {
                "headers": [h["original"] for h in batch.headers],
                "fields": fields,
                "locked": batch.status not in ImportBatch.EDITABLE,
            },
            "lines_panel": False,
        }
        if (batch.status in ImportBatch.EDITABLE and batch.status != S.UPLOADED
                and not batch.result_report):
            ctx.update(self._lines_context(batch, importer, view_filter, page))
        return ctx

    def _lines_context(self, batch, importer, view_filter, page):
        L = ImportBatchLine.Status
        counts = {r["status"]: r["n"] for r in batch.lines.values("status").annotate(n=Count("id"))}
        actions = {r["action"]: r["n"] for r in
                   batch.lines.exclude(status=L.EXCLUDED).values("action").annotate(n=Count("id"))}
        summary = {
            "total": sum(counts.values()),
            "error": counts.get(L.ERROR, 0),
            "excluded": counts.get(L.EXCLUDED, 0),
            "create": actions.get("create", 0),
            "update": actions.get("update", 0),
        }
        if view_filter not in ("all", "errors", "excluded"):
            view_filter = "errors" if summary["error"] else "all"
        qs = batch.lines.all()
        if view_filter == "errors":
            qs = qs.filter(status=L.ERROR)
        elif view_filter == "excluded":
            qs = qs.filter(status=L.EXCLUDED)

        fields = importer.get_fields()
        targets = self._mapped_targets(batch)
        key_target = importer.UNIQUE_KEY if importer.UNIQUE_KEY in targets else None
        paginator = Paginator(qs, LINES_PER_PAGE)
        page_obj = paginator.get_page(page)

        rows = []
        for line in page_obj:
            values = self._effective(batch, line, targets)
            bad = {e.get("target") for e in line.errors}
            by_target, general = {}, []
            for e in line.errors:
                if e.get("target") in values:
                    by_target.setdefault(e["target"], []).append(e["message"])
                else:
                    general.append(e)
            rows.append({
                "id": line.pk,
                "row_number": line.row_number,
                "key": values.get(key_target, "") if key_target else "",
                "excluded": line.status == L.EXCLUDED,
                "action": line.action,
                "errors": line.errors,
                "general": general,                       # errors not tied to a single cell
                "fix": [{"target": t, "label": fields[t]["label"], "value": values[t],
                         "edited": t in line.edits, "messages": msgs}
                        for t, msgs in by_target.items()],   # only the failing cells
                "edited": bool(line.edits),
                "cells": [{"target": t, "value": values[t],
                           "edited": t in line.edits, "error": t in bad} for t in targets],
            })
        return {
            "lines_panel": True,
            "line_filter": view_filter,
            "line_summary": summary,
            "line_columns": [fields[t]["label"] for t in targets],
            "line_rows": rows,
            "line_page": page_obj,
        }

    # ═════════════ maintenance (management command / Celery beat) ═════════════
    @classmethod
    def purge_expired(cls):
        now = timezone.now()
        S = ImportBatch.Status
        stale = ImportBatch.objects.filter(status=S.RUNNING).filter(cls._stale_q(now)).update(
            status=S.FAILED, finished_at=now, lease_token="", lease_expires_at=None)

        # Terminal batches keep their status (audit); only live ones expire.
        expired = ImportBatch.objects.filter(expires_at__lt=now).exclude(
            status__in=[S.RUNNING, S.COMPLETED, S.FAILED, S.EXPIRED, S.CANCELLED])
        count = 0
        for batch in expired:
            with transaction.atomic():
                cls._discard_file(batch)           # unlinked after commit
                batch.status = S.EXPIRED
                batch.save(update_fields=["file_path", "status", "updated_at"])
            count += 1

        # leftover files of failed / cancelled batches past their TTL
        for batch in ImportBatch.objects.filter(
            expires_at__lt=now, status__in=[S.FAILED, S.CANCELLED]
        ).exclude(file_path=""):
            with transaction.atomic():
                cls._discard_file(batch)
                batch.save(update_fields=["file_path", "updated_at"])

        ImportBatchLine.objects.filter(batch__expires_at__lt=now).exclude(
            batch__status=S.RUNNING).delete()
        deleted, _ = ImportBatch.objects.filter(created_at__lt=now - HISTORY_RETENTION).delete()
        return {"stale_runs": stale, "expired": count, "history_deleted": deleted}