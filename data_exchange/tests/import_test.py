"""
Import security tests (Django TestCase + unittest.mock, no pytest).

Run:  python manage.py test data_exchange.tests.test_import

Style mirrors export_tests.py: services/views are called directly through
RequestFactory, permissions are stubbed with self.grant(...), private storage
lives in a temp dir, data comes from the project factories.

GAP TESTS
---------
Tests decorated with @known_gap describe a requirement that the current code
does NOT meet yet. They are expected failures, so the suite stays green while
the gap is open. When you fix a gap the test reports "unexpected success":
delete the decorator and it becomes a normal regression test.

ADAPT: the three factory import paths below, and the two patched
has_company_permission targets if your modules differ.
"""
import csv
import io
import os
import shutil
import tempfile
import unittest
import zipfile
from datetime import timedelta
from unittest import mock

import openpyxl
from django.core.files.base import ContentFile
from django.core.files.storage import storages, default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from data_exchange.importers import MappingError
from data_exchange.importers.product import ProductImporter
from data_exchange.models.import_batch import ImportBatch, ImportBatchLine
from data_exchange.resources.inventory.product import ProductResource
from data_exchange.services import import_service
from data_exchange.services.import_service import (
    ImportService,
    ImportServiceError,
)
from data_exchange.views.imports import _csv_safe, import_errors_csv

from inventory.models import Product

# ── ADAPT: import paths of your factories ──────────────────────────────────
from tests.factories.company_factory import CompanyFactory
from tests.factories.product_factory import ProductFactory, ProductsCategoryFactory, UomFactory
from tests.factories.user_factory import UserFactory
from tests.mixins import PermissionStubMixin, PrivateStorageMixin

# ───────────────────────────────────────────────────────────────────────────

known_gap = unittest.expectedFailure   # use for future gaps; none are open right now

RESOURCE_KEY = "products"
PERM_IMPORT = "inventory.add_product"
PERM_CHANGE = ProductImporter.UPDATE_PERMISSION            # "inventory.change_product"
PERM_PRICING = ProductImporter.FIELD_PERMISSIONS["default_price"]
PERM_COSTING = ProductImporter.FIELD_PERMISSIONS["costing_method"]

H_NAME, H_SKU, H_TYPE, H_UOM = (
    "Product Name", "Internal Reference", "Product Type", "Unit of Measure",
)


# ── pure unit tests ────────────────────────────────────────────────────────

class CsvSafeTests(SimpleTestCase):
    """Formula neutralisation used by the downloadable errors.csv."""

    def test_formula_prefixes_are_neutralized(self):
        for value in ['=HYPERLINK("http://evil","x")', "+1+1", "@SUM(1,1)",
                      "-2+3", "\t=1+1", "\r=1+1", " =1+1", "\n@x"]:
            with self.subTest(value=value):
                self.assertTrue(_csv_safe(value).startswith("'"))

    def test_safe_values_untouched(self):
        for value in ["plain", "", None, "a=b", "SKU-1"]:
            with self.subTest(value=value):
                self.assertEqual(_csv_safe(value), str(value or ""))


class ImportTestCase(PermissionStubMixin, PrivateStorageMixin, TestCase):

    permission_targets = (
            "data_exchange.services.import_service.has_company_permission",
            "data_exchange.importers.base.has_company_permission",
        )

    def setUp(self):
            super().setUp()
            self.setup_storage("imports", "data_exchange.storage.PrivateImportStorage")
            self.setup_permissions()

            self.user_a = UserFactory.create()
            self.user_b = UserFactory.create()
            self.company_a = CompanyFactory.create(self.user_a)
            self.company_b = CompanyFactory.create(self.user_b)
            self.uom = UomFactory.get().name
            self.cat_name = "Base Cat"
            ProductsCategoryFactory.create(company=self.company_a, name=self.cat_name)

            self.grant(self.user_a, self.company_a, PERM_IMPORT, PERM_CHANGE)
            self.grant(self.user_b, self.company_b, PERM_IMPORT, PERM_CHANGE)

        # ── service / request ──
    def service(self, user=None, company=None):
            request = RequestFactory().post("/import/")
            request.user = user or self.user_a
            request.company = company or self.company_a
            return ImportService(request)


    @property
    def storage(self):
        return storages["imports"]

    # ── file builders ──
    def row(self, **over):
        base = {H_NAME: "Alpha", H_SKU: "IMP-1", H_TYPE: "storable", H_UOM: self.uom,
                "Product Category": self.cat_name}
        base.update(over)
        return base

    @staticmethod
    def csv_bytes(rows):
        headers = list(rows[0])
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=headers)
        w.writeheader()
        w.writerows(rows)
        return buf.getvalue().encode("utf-8")

    @staticmethod
    def xlsx_bytes(rows, extra_sheets=0):
        wb = openpyxl.Workbook()
        ws = wb.active
        for r in rows:
            ws.append(r)
        for i in range(extra_sheets):
            wb.create_sheet(f"extra{i}").append(["x"])
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()

    @staticmethod
    def upload_file(data, name="products.csv"):
        return SimpleUploadedFile(name, data)

    def upload(self, rows=None, svc=None, raw=None, name="products.csv"):
        svc = svc or self.service()
        data = raw if raw is not None else self.csv_bytes(rows or [self.row()])
        return svc, svc.upload(self.upload_file(data, name), RESOURCE_KEY)

    def tested(self, rows=None, svc=None):
        svc, batch = self.upload(rows, svc)
        return svc, svc.test(batch.pk)

    def import_all(self, rows=None):
        svc, batch = self.tested(rows)
        self.assertEqual(batch.status, ImportBatch.Status.TESTED,
                         getattr(batch, "test_report", None))
        return svc, svc.execute(batch.pk, confirmed=True)

    def _stored_files(self):
        found = []
        for root, _, files in os.walk(self._tmp):
            found += [os.path.join(root, f) for f in files]
        return found

    def product_count(self, company=None):
        return Product.objects.filter(company=company or self.company_a).count()


# ══════════════════════════════════════════════════════════════════════════
# 1. PRIVATE STORAGE (critical)
# ══════════════════════════════════════════════════════════════════════════

class PrivateStorageTests(ImportTestCase):

    def test_imports_storage_has_no_public_url(self):
        with self.assertRaises(ValueError):
            self.storage.url("data_exchange/imports/x.csv")

    def test_upload_lands_in_private_storage_only(self):
        _, batch = self.upload()
        self.assertTrue(self.storage.exists(batch.file_path))
        self.assertFalse(default_storage.exists(batch.file_path))
        self.assertIn(str(self.company_a.pk), batch.file_path)

    def test_stored_file_matches_upload_hash(self):
        import hashlib
        raw = self.csv_bytes([self.row()])
        _, batch = self.upload(raw=raw)
        self.assertEqual(batch.file_sha256, hashlib.sha256(raw).hexdigest())

    def test_missing_imports_alias_fails_closed(self):
        """No 'imports' alias must be an error, never a silent default fallback."""
        with override_settings(STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }):
            with self.assertRaises(Exception):
                self.service()

    def test_service_module_has_no_default_storage_reference(self):
        # `default_storage` is imported (unused) in import_service.py: remove it.
        self.assertFalse(hasattr(import_service, "default_storage"))


# ══════════════════════════════════════════════════════════════════════════
# 2. COMPANY-SCOPED RELATIONS AND RECORDS (critical)
# ══════════════════════════════════════════════════════════════════════════

class CompanyScopeTests(ImportTestCase):

    def test_created_products_belong_to_active_company(self):
        _, batch = self.import_all()
        self.assertEqual(batch.status, ImportBatch.Status.COMPLETED)
        product = Product.objects.get(sku="IMP-1")
        self.assertEqual(product.company, self.company_a)

    def test_category_of_another_company_is_rejected(self):
        ProductsCategoryFactory.create(company=self.company_b, name="Secret Cat")
        _, batch = self.tested([self.row(**{"Product Category": "Secret Cat"})])
        self.assertEqual(batch.status, ImportBatch.Status.TEST_FAILED)
        line = batch.lines.get()
        self.assertEqual(line.status, ImportBatchLine.Status.ERROR)
        self.assertTrue(any(e.get("target") == "category" for e in line.errors))
        self.assertEqual(self.product_count(), 0)

    def test_own_category_is_resolved(self):
        cat = ProductsCategoryFactory.create(company=self.company_a, name="Mine")
        self.import_all([self.row(**{"Product Category": "Mine"})])
        self.assertEqual(Product.objects.get(sku="IMP-1").category, cat)

    def test_same_sku_in_other_company_is_not_updated(self):
        """CRITICAL: import_id_fields=('sku',) must never match another tenant's row."""
        foreign = ProductFactory.create(
            company=self.company_b, sku="IMP-1", name="Bravo original")
        self.import_all([self.row(**{H_NAME: "Hijacked"})])

        foreign.refresh_from_db()
        self.assertEqual(foreign.name, "Bravo original")
        self.assertEqual(foreign.company, self.company_b)
        mine = Product.objects.get(company=self.company_a, sku="IMP-1")
        self.assertEqual(mine.name, "Hijacked")
        self.assertNotEqual(mine.pk, foreign.pk)

    def test_same_sku_in_other_company_is_reported_as_create(self):
        ProductFactory.create(company=self.company_b, sku="IMP-1")
        _, batch = self.tested()
        self.assertEqual(batch.lines.get().action, "create")

    def test_existing_own_sku_is_an_update(self):
        ProductFactory.create(company=self.company_a, sku="IMP-1", name="Old")
        _, batch = self.tested([self.row(**{H_NAME: "New"})])
        self.assertEqual(batch.lines.get().action, "update")

    def test_batches_are_isolated_by_company_and_user(self):
        _, batch = self.upload()
        with self.assertRaises(ImportServiceError):
            self.service(self.user_b, self.company_b).get_batch(batch.pk)
        other_user_same_company = UserFactory.create()
        self.grant(other_user_same_company, self.company_a, PERM_IMPORT)
        with self.assertRaises(ImportServiceError):
            self.service(other_user_same_company, self.company_a).get_batch(batch.pk)

    def test_import_requires_permission(self):
        self.granted.clear()
        with self.assertRaises(ImportServiceError):
            self.upload()
        self.assertEqual(ImportBatch.objects.count(), 0)

    def test_permission_is_rechecked_on_every_batch_access(self):
        _, batch = self.upload()
        self.granted.clear()
        with self.assertRaises(ImportServiceError):
            self.service().get_batch(batch.pk)

    def test_resource_without_company_fails_closed(self):
        # ProductResource only scopes the category widget `if company:`.
        with self.assertRaises(Exception):
            ProductResource(company=None)


# ══════════════════════════════════════════════════════════════════════════
# 3. TRANSACTIONS / ROLLBACK (critical)
# ══════════════════════════════════════════════════════════════════════════

class TransactionTests(ImportTestCase):

    TWO_ROWS = [
        {H_NAME: "One", H_SKU: "T-1", H_TYPE: "storable", H_UOM: None},
        {H_NAME: "Two", H_SKU: "T-2", H_TYPE: "storable", H_UOM: None},
    ]

    def rows(self):
        return [{**r, H_UOM: self.uom, "Product Category": self.cat_name}
                for r in self.TWO_ROWS]

    def test_dry_run_test_changes_nothing(self):
        _, batch = self.tested(self.rows())
        self.assertEqual(batch.status, ImportBatch.Status.TESTED)
        self.assertEqual(self.product_count(), 0)

    def test_execute_requires_confirmation(self):
        svc, batch = self.tested(self.rows())
        with self.assertRaises(ImportServiceError):
            svc.execute(batch.pk, confirmed=False)
        self.assertEqual(self.product_count(), 0)

    def test_execute_requires_successful_test(self):
        svc, batch = self.upload(self.rows())
        with self.assertRaises(ImportServiceError):
            svc.execute(batch.pk, confirmed=True)
        self.assertEqual(self.product_count(), 0)

    def test_editing_after_test_invalidates_it(self):
        svc, batch = self.tested(self.rows())
        line = batch.lines.first()
        svc.edit_line(batch.pk, line.pk, "name", "Changed")
        with self.assertRaises(ImportServiceError):
            svc.execute(batch.pk, confirmed=True)

    def test_completed_import_cannot_run_twice(self):
        svc, batch = self.tested(self.rows())
        svc.execute(batch.pk, confirmed=True)
        with self.assertRaises(ImportServiceError):
            svc.execute(batch.pk, confirmed=True)
        self.assertEqual(self.product_count(), 2)

    def test_failure_midway_rolls_back_every_row(self):
        svc, batch = self.tested(self.rows())
        real_save, calls = Product.save, {"n": 0}

        def flaky(instance, *a, **k):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("boom")
            return real_save(instance, *a, **k)

        with mock.patch.object(Product, "save", flaky):
            batch = svc.execute(batch.pk, confirmed=True)

        self.assertEqual(batch.status, ImportBatch.Status.FAILED)
        self.assertFalse(batch.result_report["ok"])
        self.assertEqual(self.product_count(), 0)          # row 1 rolled back too
        self.assertTrue(batch.lines.exists())              # staged data kept for retry/audit
        self.assertTrue(self.storage.exists(batch.file_path))

    def test_unexpected_exception_marks_failed_and_writes_nothing(self):
        svc, batch = self.tested(self.rows())
        with mock.patch(
            "data_exchange.importers.base.BaseImporter.execute",
            side_effect=RuntimeError("kaboom"),
        ):
            batch = svc.execute(batch.pk, confirmed=True)
        self.assertEqual(batch.status, ImportBatch.Status.FAILED)
        self.assertEqual(self.product_count(), 0)
        self.assertNotIn("kaboom", str(batch.result_report))   # no internals leaked

    def test_excluded_rows_are_not_imported(self):
        svc, batch = self.tested(self.rows())
        svc.exclude_line(batch.pk, batch.lines.get(row_number=3).pk)
        batch = svc.test(batch.pk)
        svc.execute(batch.pk, confirmed=True)
        self.assertEqual(list(Product.objects.values_list("sku", flat=True)), ["T-1"])

    def test_execute_runs_inside_one_explicit_atomic_block(self):
        svc, batch = self.tested(self.rows())
        seen = {}

        def probe(prepared):
            seen["depth"] = len(transaction.get_connection().savepoint_ids)
            return {"ok": True, "totals": {}, "errors": [], "error_count": 0}

        before = len(transaction.get_connection().savepoint_ids)
        with mock.patch("data_exchange.importers.base.BaseImporter.execute",
                        side_effect=probe):
            svc.execute(batch.pk, confirmed=True)
        self.assertGreater(seen["depth"], before)

    def test_not_ok_result_rolls_back_even_without_exception(self):
        svc, batch = self.tested(self.rows())

        def write_then_report_failure(prepared):
            ProductFactory.create(company=self.company_a, sku="LEAK")
            return {"ok": False, "totals": {}, "errors": [], "error_count": 1}

        with mock.patch("data_exchange.importers.base.BaseImporter.execute",
                        side_effect=write_then_report_failure):
            batch = svc.execute(batch.pk, confirmed=True)
        self.assertEqual(batch.status, ImportBatch.Status.FAILED)
        self.assertFalse(Product.objects.filter(sku="LEAK").exists())


# ══════════════════════════════════════════════════════════════════════════
# 4. EXECUTION LEASES / HEARTBEATS (critical)
# ══════════════════════════════════════════════════════════════════════════

class LeaseTests(ImportTestCase):

    def running_batch(self, started_ago):
        _, batch = self.tested()
        ImportBatch.objects.filter(pk=batch.pk).update(
            status=ImportBatch.Status.RUNNING,
            started_at=timezone.now() - started_ago,
        )
        return batch

    def test_fresh_running_batch_blocks_second_execute(self):
        batch = self.running_batch(timedelta(seconds=5))
        with self.assertRaises(ImportServiceError):
            self.service().execute(batch.pk, confirmed=True)

    def test_expired_lease_is_released_and_batch_fails(self):
        batch = self.running_batch(timedelta(minutes=1))
        ImportBatch.objects.filter(pk=batch.pk).update(
            lease_expires_at=timezone.now() - timedelta(seconds=1))
        with self.assertRaises(ImportServiceError):      # FAILED => can't execute
            self.service().execute(batch.pk, confirmed=True)
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.FAILED)

    def test_alive_worker_with_heartbeat_is_not_released(self):
        """A slow-but-alive worker (recent heartbeat) must keep its lease even if
        started_at is older than RUNNING_STALE_AFTER."""
        batch = self.running_batch(timedelta(hours=2))
        ImportBatch.objects.filter(pk=batch.pk).update(
            lease_expires_at=timezone.now() + timedelta(minutes=5))   # new field
        with self.assertRaises(ImportServiceError):
            self.service().execute(batch.pk, confirmed=True)
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.RUNNING)

    def test_worker_that_lost_its_lease_cannot_finish(self):
        """_finish() must compare a lease token and refuse to overwrite a batch
        that was released/re-claimed by someone else."""
        svc, batch = self.tested()
        stolen = {}

        def steal(prepared):
            ImportBatch.objects.filter(pk=batch.pk).update(lease_token="other")  # new field
            stolen["done"] = True
            return {"ok": True, "totals": {}, "errors": [], "error_count": 0}

        with mock.patch("data_exchange.importers.base.BaseImporter.execute",
                        side_effect=steal):
            with self.assertRaises(ImportServiceError):
                svc.execute(batch.pk, confirmed=True)
        batch.refresh_from_db()
        self.assertNotEqual(batch.status, ImportBatch.Status.COMPLETED)

    def test_stale_release_is_scoped_to_the_requested_batch(self):
        """_release_stale_runs must not fail stale runs of other companies/batches."""
        # a stale RUNNING batch in ANOTHER company
        svc_b = self.service(self.user_b, self.company_b)
        ProductsCategoryFactory.create(company=self.company_b, name=self.cat_name)
        _, other = self.tested(svc=svc_b)
        ImportBatch.objects.filter(pk=other.pk).update(
            status=ImportBatch.Status.RUNNING,
            started_at=timezone.now() - timedelta(hours=2),
            lease_expires_at=None,
        )

        _, mine = self.tested()
        self.service().execute(mine.pk, confirmed=True)

        other.refresh_from_db()
        self.assertEqual(other.status, ImportBatch.Status.RUNNING)


# ══════════════════════════════════════════════════════════════════════════
# 5. FIELD ALLOWLISTS AND FIELD-LEVEL PERMISSIONS (high)
# ══════════════════════════════════════════════════════════════════════════

class FieldAllowlistTests(ImportTestCase):

    def mapping(self, batch, **over):
        m = dict(batch.mapping)
        m.update(over)
        return m

    def test_unknown_target_is_rejected(self):
        svc, batch = self.upload()
        with self.assertRaises(MappingError):
            svc.save_mapping(batch.pk, self.mapping(batch, password=H_NAME))

    def test_computed_field_is_not_importable(self):
        svc, batch = self.upload()
        with self.assertRaises(MappingError):
            svc.save_mapping(batch.pk, self.mapping(batch, inventory_valuation=H_NAME))

    def test_readonly_id_is_not_importable(self):
        svc, batch = self.upload()
        with self.assertRaises(MappingError):
            svc.save_mapping(batch.pk, self.mapping(batch, id=H_NAME))

    def test_column_cannot_map_to_two_targets(self):
        svc, batch = self.upload()
        with self.assertRaises(MappingError):
            svc.save_mapping(batch.pk, self.mapping(batch, barcode=H_NAME))

    def test_unmapped_required_field_is_rejected(self):
        svc, batch = self.upload()
        with self.assertRaises(MappingError):
            svc.save_mapping(batch.pk, self.mapping(batch, sku=None))

    def test_tampered_stored_mapping_is_revalidated_by_test(self):
        svc, batch = self.upload()
        batch.mapping = self.mapping(batch, is_superuser=H_NAME)
        batch.save(update_fields=["mapping"])
        with self.assertRaises(MappingError):
            svc.test(batch.pk)

    def test_edit_of_unmapped_field_is_rejected(self):
        svc, batch = self.upload()
        line = batch.lines.get()
        with self.assertRaises(ImportServiceError):
            svc.edit_line(batch.pk, line.pk, "costing_method", "fifo")

    def test_importer_fields_are_a_subset_of_the_resource(self):
        svc = self.service()
        _, importer = svc._build(RESOURCE_KEY)
        self.assertLessEqual(set(importer.get_fields()), set(importer.resource.fields))
        self.assertNotIn("inventory_valuation", importer.get_fields())
        self.assertNotIn("id", importer.get_fields())

    # ── field-level permissions: export has them, import does not ──
    def test_pricing_fields_hidden_without_permission(self):
        _, importer = self.service()._build(RESOURCE_KEY)
        self.assertNotIn("default_price", importer.get_fields())
        self.assertNotIn("max_discount_percent", importer.get_fields())

    def test_costing_field_hidden_without_permission(self):
        _, importer = self.service()._build(RESOURCE_KEY)
        self.assertNotIn("costing_method", importer.get_fields())

    def test_price_column_is_not_auto_mapped_without_permission(self):
        _, batch = self.upload([self.row(**{"Selling Price": "999"})])
        self.assertIsNone(batch.mapping.get("default_price"))

    def test_price_cannot_be_written_without_permission(self):
        svc, batch = self.upload([self.row(**{"Selling Price": "999"})])
        try:
            batch = svc.test(batch.pk)
            svc.execute(batch.pk, confirmed=True)
        except (ImportServiceError, MappingError):
            pass
        product = Product.objects.filter(sku="IMP-1").first()
        self.assertTrue(product is None or product.default_price != 999)

    def test_price_field_available_with_permission(self):
        self.grant(self.user_a, self.company_a, PERM_PRICING)
        _, importer = self.service()._build(RESOURCE_KEY)
        self.assertIn("default_price", importer.get_fields())

    def test_updating_existing_rows_needs_change_permission(self):
        """User has only add_product; updating an existing SKU must be refused."""
        self.granted.discard((self.user_a.pk, self.company_a.pk, PERM_CHANGE))
        existing = ProductFactory.create(company=self.company_a, sku="IMP-1", name="Old")
        _, batch = self.tested([self.row(**{H_NAME: "Overwritten"})])
        self.assertEqual(batch.status, ImportBatch.Status.TEST_FAILED)
        existing.refresh_from_db()
        self.assertEqual(existing.name, "Old")

    def test_creating_rows_needs_only_add_permission(self):
        self.granted.discard((self.user_a.pk, self.company_a.pk, PERM_CHANGE))
        _, batch = self.import_all()
        self.assertEqual(batch.status, ImportBatch.Status.COMPLETED)

    def test_create_without_price_column_defaults_price_to_zero(self):
        _, batch = self.import_all()
        self.assertEqual(batch.status, ImportBatch.Status.COMPLETED)
        self.assertEqual(Product.objects.get(sku="IMP-1").default_price, 0)

    def test_update_without_price_column_keeps_existing_price(self):
        from decimal import Decimal
        ProductFactory.create(company=self.company_a, sku="IMP-1",
                              default_price=Decimal("77.00"))
        self.import_all([self.row(**{H_NAME: "Renamed"})])
        self.assertEqual(Product.objects.get(sku="IMP-1").default_price, Decimal("77.00"))

    def test_database_errors_are_not_leaked_to_the_user(self):
        svc, batch = self.tested()
        with mock.patch.object(Product, "save",
                               side_effect=__import__("django").db.IntegrityError(
                                   'null value in column "secret_col" of relation "x"')):
            batch = svc.execute(batch.pk, confirmed=True)
        self.assertNotIn("secret_col", str(batch.result_report))
        self.assertNotIn("relation", str(batch.result_report))

    def test_missing_category_is_a_validation_error_not_a_db_error(self):
        _, batch = self.tested([self.row(**{"Product Category": ""})])
        self.assertEqual(batch.status, ImportBatch.Status.TEST_FAILED)
        line = batch.lines.get()
        self.assertTrue(any(e.get("target") == "category" and "required" in e["message"]
                            for e in line.errors), line.errors)
        self.assertNotIn("could not be saved", str(batch.test_report))

    def test_decimal_max_is_enforced(self):
        self.grant(self.user_a, self.company_a, PERM_PRICING)
        _, batch = self.tested([self.row(**{"Maximum Discount (%)": "150"})])
        self.assertEqual(batch.status, ImportBatch.Status.TEST_FAILED)

    def test_string_length_follows_model_max_length(self):
        too_long = "x" * 600     # under MAX_CELL_LENGTH, over any CharField limit
        _, batch = self.tested([self.row(**{H_SKU: too_long})])
        self.assertEqual(batch.status, ImportBatch.Status.TEST_FAILED)


# ══════════════════════════════════════════════════════════════════════════
# 6. FILE LIMITS: size, rows, XLSX bombs / sheets / columns (high)
# ══════════════════════════════════════════════════════════════════════════

class FileLimitTests(ImportTestCase):

    def test_rejects_wrong_extension(self):
        with self.assertRaises(ImportServiceError):
            self.upload(raw=b"x", name="evil.exe")

    def test_rejects_oversize_file(self):
        with mock.patch.object(import_service, "MAX_IMPORT_BYTES", 10):
            with self.assertRaises(ImportServiceError):
                self.upload(raw=self.csv_bytes([self.row()]))

    def test_rejects_empty_file(self):
        with self.assertRaises(ImportServiceError):
            self.upload(raw=b"")

    def test_rejects_xlsx_without_zip_signature(self):
        with self.assertRaises(ImportServiceError):
            self.upload(raw=b"not a zip", name="p.xlsx")

    def test_rejects_csv_with_binary_content(self):
        with self.assertRaises(ImportServiceError):
            self.upload(raw=b"a,b\n\x00\x01,2\n")

    def test_rejects_non_utf8_csv(self):
        with self.assertRaises(ImportServiceError):
            self.upload(raw="Name,Sku\nÉclair,1\n".encode("latin-1"))

    def test_rejects_too_many_rows(self):
        rows = [self.row(**{H_SKU: f"R-{i}"}) for i in range(5)]
        with mock.patch.object(import_service, "MAX_IMPORT_ROWS", 3):
            with self.assertRaises(ImportServiceError):
                self.upload(rows)

    def test_rejects_duplicate_headers(self):
        raw = f"{H_NAME},{H_NAME},{H_SKU}\na,b,c\n".encode()
        with self.assertRaises(ImportServiceError):
            self.upload(raw=raw)

    def test_valid_xlsx_is_accepted(self):
        raw = self.xlsx_bytes([
            [H_NAME, H_SKU, H_TYPE, H_UOM],
            ["Alpha", "X-1", "storable", self.uom],
        ])
        _, batch = self.upload(raw=raw, name="p.xlsx")
        self.assertEqual(batch.row_count, 1)

    def test_xlsx_decompression_bomb_is_rejected(self):
        """A small .xlsx that inflates to tens of MB must be refused BEFORE parsing
        (inspect zipfile.infolist(): total/per-member uncompressed size, ratio, count)."""
        raw = self.xlsx_bytes([[H_NAME, H_SKU, H_TYPE, H_UOM],
                               ["A", "B-1", "storable", self.uom]])
        buf = io.BytesIO(raw)
        with zipfile.ZipFile(buf, "a", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/junk.bin", b"\0" * (40 * 1024 * 1024))
        bomb = buf.getvalue()
        self.assertLess(len(bomb), import_service.MAX_IMPORT_BYTES)   # passes the 5 MB check
        with self.assertRaises(ImportServiceError):
            self.upload(raw=bomb, name="bomb.xlsx")

    def test_xlsx_with_many_worksheets_is_rejected(self):
        raw = self.xlsx_bytes([[H_NAME, H_SKU, H_TYPE, H_UOM],
                               ["A", "S-1", "storable", self.uom]], extra_sheets=8)
        with self.assertRaises(ImportServiceError):
            self.upload(raw=raw, name="sheets.xlsx")

    def test_xlsx_with_too_many_columns_is_rejected(self):
        raw = self.xlsx_bytes([[f"col{i}" for i in range(300)],
                               [str(i) for i in range(300)]])
        with self.assertRaises(ImportServiceError):
            self.upload(raw=raw, name="wide.xlsx")

    def test_csv_with_too_many_columns_is_rejected(self):
        header = ",".join(f"col{i}" for i in range(300))
        values = ",".join(str(i) for i in range(300))
        with self.assertRaises(ImportServiceError):
            self.upload(raw=f"{header}\n{values}\n".encode())


# ══════════════════════════════════════════════════════════════════════════
# 7. CSV SANITIZATION AND CELL LENGTH (high)
# ══════════════════════════════════════════════════════════════════════════

class CsvAndCellTests(ImportTestCase):

    def test_errors_csv_neutralizes_formulas(self):
        svc, batch = self.upload([self.row(**{
            H_NAME: '=HYPERLINK("http://evil","x")', H_TYPE: "bogus"})])
        svc.test(batch.pk)

        request = RequestFactory().get("/x/")
        request.user, request.company = self.user_a, self.company_a
        with mock.patch(
            "data_exchange.views.imports.ImportService", return_value=svc
        ):
            response = import_errors_csv(request, batch.pk)

        self.assertEqual(response.status_code, 200)
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertGreater(len(rows), 1)
        for cell in rows[1]:
            self.assertFalse(cell.startswith(("=", "+", "@", "-")), cell)
        self.assertIn("'=HYPERLINK", ",".join(rows[1]))

    def test_errors_csv_for_unknown_batch_is_400(self):
        request = RequestFactory().get("/x/")
        request.user, request.company = self.user_a, self.company_a
        response = import_errors_csv(request, "00000000-0000-0000-0000-000000000000")
        self.assertEqual(response.status_code, 400)

    def test_formula_cells_are_stored_as_text_only(self):
        self.import_all([self.row(**{H_NAME: "=1+1"})])
        self.assertEqual(Product.objects.get(sku="IMP-1").name, "=1+1")

    def test_overlong_cell_is_rejected_not_truncated(self):
        with self.assertRaises(ImportServiceError):
            self.upload([self.row(**{"Internal Description": "x" * 2000})])
        self.assertEqual(ImportBatch.objects.count(), 0)
        self.assertEqual(self._stored_files(), [])

    def test_overlong_edit_is_rejected_not_truncated(self):
        svc, batch = self.upload([self.row(**{"Internal Description": "ok"})])
        line = batch.lines.get()
        with self.assertRaises(ImportServiceError):
            svc.edit_line(batch.pk, line.pk, "description", "y" * 2000)

    def test_overlong_header_is_rejected(self):
        raw = f"{'h' * 5000},{H_SKU}\na,b\n".encode()
        with self.assertRaises(ImportServiceError):
            self.upload(raw=raw)

    def test_blank_barcode_is_not_a_duplicate(self):
        rows = [self.row(**{H_NAME: "Bar A", H_SKU: "B-1", "Barcode": ""}),
                self.row(**{H_NAME: "Bar B", H_SKU: "B-2", "Barcode": ""})]
        _, batch = self.import_all(rows)
        self.assertEqual(batch.status, ImportBatch.Status.COMPLETED)
        self.assertEqual(self.product_count(), 2)

    def test_duplicate_sku_in_file_is_flagged(self):
        _, batch = self.tested([self.row(), self.row()])
        self.assertEqual(batch.status, ImportBatch.Status.TEST_FAILED)


# ══════════════════════════════════════════════════════════════════════════
# 8. AUDIT RETENTION AND FILE CLEANUP (medium)
# ══════════════════════════════════════════════════════════════════════════

class AuditAndCleanupTests(ImportTestCase):

    def test_completed_import_deletes_file_and_staged_rows_keeps_audit(self):
        svc, batch = self.tested()
        path = batch.file_path
        with self.captureOnCommitCallbacks(execute=True):
            batch = svc.execute(batch.pk, confirmed=True)
        self.assertEqual(batch.status, ImportBatch.Status.COMPLETED)
        self.assertFalse(self.storage.exists(path))
        self.assertEqual(batch.lines.count(), 0)
        batch.refresh_from_db()
        self.assertTrue(batch.file_sha256)
        self.assertEqual(batch.created_by, self.user_a)
        self.assertTrue(batch.result_report["ok"])

    def test_cancel_deletes_file_and_rows(self):
        svc, batch = self.upload()
        path = batch.file_path
        with self.captureOnCommitCallbacks(execute=True):
            batch = svc.cancel(batch.pk)
        self.assertEqual(batch.status, ImportBatch.Status.CANCELLED)
        self.assertFalse(self.storage.exists(path))
        self.assertEqual(batch.lines.count(), 0)

    def test_completed_batch_cannot_be_cancelled(self):
        svc, batch = self.tested()
        svc.execute(batch.pk, confirmed=True)
        with self.assertRaises(ImportServiceError):
            svc.cancel(batch.pk)

    def test_failed_upload_leaves_no_orphan_file(self):
        with mock.patch.object(ImportBatch.objects, "create",
                               side_effect=RuntimeError("db down")):
            with self.assertRaises(RuntimeError):
                self.upload()
        self.assertEqual(self._stored_files(), [])

    def test_purge_expires_old_batches_and_deletes_files(self):
        _, batch = self.upload()
        path = batch.file_path
        ImportBatch.objects.filter(pk=batch.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1))
        with self.captureOnCommitCallbacks(execute=True):
            stats = ImportService.purge_expired()
        batch.refresh_from_db()
        self.assertEqual(stats["expired"], 1)
        self.assertEqual(batch.status, ImportBatch.Status.EXPIRED)
        self.assertEqual(batch.file_path, "")
        self.assertFalse(self.storage.exists(path))
        self.assertEqual(batch.lines.count(), 0)

    def test_expired_batch_cannot_be_used(self):
        svc, batch = self.upload()
        ImportBatch.objects.filter(pk=batch.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1))
        with self.assertRaises(ImportServiceError):
            svc.get_batch(batch.pk)

    def test_purge_deletes_history_after_retention(self):
        _, batch = self.import_all()
        ImportBatch.objects.filter(pk=batch.pk).update(
            created_at=timezone.now() - import_service.HISTORY_RETENTION - timedelta(days=1))
        ImportService.purge_expired()
        self.assertFalse(ImportBatch.objects.filter(pk=batch.pk).exists())

    def test_purge_keeps_recent_history(self):
        _, batch = self.import_all()
        ImportService.purge_expired()
        self.assertTrue(ImportBatch.objects.filter(pk=batch.pk).exists())

    def test_purge_fails_stale_running_batches(self):
        _, batch = self.tested()
        ImportBatch.objects.filter(pk=batch.pk).update(
            status=ImportBatch.Status.RUNNING,
            started_at=timezone.now() - import_service.RUNNING_STALE_AFTER - timedelta(minutes=1))
        stats = ImportService.purge_expired()
        batch.refresh_from_db()
        self.assertEqual(stats["stale_runs"], 1)
        self.assertEqual(batch.status, ImportBatch.Status.FAILED)

    def test_purge_does_not_overwrite_cancelled_status(self):
        """The expiry query only excludes RUNNING/COMPLETED/FAILED/EXPIRED, so an old
        CANCELLED batch is rewritten to EXPIRED and the audit trail changes."""
        svc, batch = self.upload()
        svc.cancel(batch.pk)
        ImportBatch.objects.filter(pk=batch.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1))
        ImportService.purge_expired()
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.CANCELLED)

    def test_file_is_deleted_only_after_commit(self):
        """Deleting inside the transaction loses the file if the transaction rolls
        back. Use transaction.on_commit(lambda: storage.delete(path))."""
        svc, batch = self.upload()
        path = batch.file_path
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            svc.cancel(batch.pk)
            self.assertTrue(self.storage.exists(path))     # not gone yet
        self.assertTrue(callbacks)



from accounting.models import Tax
from data_exchange.resources.widgets.M2M_widget import CompanyManyToManyWidget
from tests.factories.tax_factory import TaxFactory

PERM_TAXES = ProductImporter.FIELD_PERMISSIONS["sales_taxes"]
H_STAX, H_PTAX = "Sales Taxes", "Purchase Taxes"

class TaxImportTests(ImportTestCase):

    def setUp(self):
        super().setUp()
        self.grant(self.user_a, self.company_a, PERM_TAXES)
        self.vat = TaxFactory.create(company=self.company_a, name="VAT18")
        self.exc = TaxFactory.create(company=self.company_a, name="EXC10")

    def codes(self, attr="sales_taxes", sku="IMP-1"):
        product = Product.objects.get(company=self.company_a, sku=sku)
        return sorted(getattr(product, attr).values_list("name", flat=True))

    def errors(self, batch):
        return batch.lines.get().errors

    # permissions
    def test_tax_fields_hidden_without_permission(self):
        self.revoke(self.user_a, self.company_a, PERM_TAXES)
        _, importer = self.service()._build(RESOURCE_KEY)
        self.assertNotIn("sales_taxes", importer.get_fields())
        self.assertNotIn("purchase_taxes", importer.get_fields())

    def test_tax_column_not_mapped_or_written_without_permission(self):
        self.granted.discard((self.user_a.pk, self.company_a.pk, PERM_TAXES))
        _, batch = self.upload([self.row(**{H_STAX: "VAT18"})])
        self.assertIsNone(batch.mapping.get("sales_taxes"))
        self.import_all([self.row(**{H_STAX: "VAT18"})])
        self.assertEqual(self.codes(), [])

    # happy paths
    def test_codes_are_imported(self):
        self.import_all([self.row(**{H_STAX: "VAT18,EXC10"})])
        self.assertEqual(self.codes(), ["EXC10", "VAT18"])

    def test_sales_and_purchase_taxes_are_independent(self):
        self.import_all([self.row(**{H_STAX: "VAT18", H_PTAX: "EXC10"})])
        self.assertEqual(self.codes("sales_taxes"), ["VAT18"])
        self.assertEqual(self.codes("purchase_taxes"), ["EXC10"])

    def test_separators_case_and_duplicates_are_normalised(self):
        self.import_all([self.row(**{H_STAX: " vat18 ; EXC10 , VAT18 "})])
        self.assertEqual(self.codes(), ["EXC10", "VAT18"])

    def test_alias_header_is_auto_mapped(self):
        _, batch = self.upload([self.row(**{"Output Tax": "VAT18"})])
        self.assertEqual(batch.mapping.get("sales_taxes"), "Output Tax")

    # validation
    def test_unknown_code_is_a_row_error(self):
        _, batch = self.tested([self.row(**{H_STAX: "VAT18,NOPE"})])
        self.assertEqual(batch.status, ImportBatch.Status.TEST_FAILED)
        errs = self.errors(batch)
        self.assertTrue(any(e.get("target") == "sales_taxes" and "NOPE" in e["message"]
                            for e in errs), errs)
        self.assertEqual(self.product_count(), 0)

    def test_other_companys_tax_is_rejected(self):
        TaxFactory.create(company=self.company_b, name="B-ONLY")
        _, batch = self.tested([self.row(**{H_STAX: "B-ONLY"})])
        self.assertEqual(batch.status, ImportBatch.Status.TEST_FAILED)
        self.assertEqual(self.product_count(), 0)

    def test_same_code_in_other_company_resolves_to_own_tax(self):
        # Needs Tax.code unique per company, not globally. Skip if yours is global.
        other = TaxFactory.create(company=self.company_b, name="VAT18")
        self.import_all([self.row(**{H_STAX: "VAT18"})])
        product = Product.objects.get(company=self.company_a, sku="IMP-1")
        self.assertEqual(list(product.sales_taxes.all()), [self.vat])
        self.assertNotIn(other, product.sales_taxes.all())

    def test_fixing_the_cell_clears_the_error(self):
        svc, batch = self.tested([self.row(**{H_STAX: "NOPE"})])
        svc.edit_line(batch.pk, batch.lines.get().pk, "sales_taxes", "VAT18")
        batch = svc.test(batch.pk)
        self.assertEqual(batch.status, ImportBatch.Status.TESTED)
        svc.execute(batch.pk, confirmed=True)
        self.assertEqual(self.codes(), ["VAT18"])

    # updates
    def test_update_replaces_taxes(self):
        ProductFactory.create(company=self.company_a, sku="IMP-1", sales_taxes=[self.vat])
        self.import_all([self.row(**{H_STAX: "EXC10"})])
        self.assertEqual(self.codes(), ["EXC10"])

    def test_blank_cell_clears_taxes_on_update(self):
        ProductFactory.create(company=self.company_a, sku="IMP-1", sales_taxes=[self.vat])
        self.import_all([self.row(**{H_STAX: ""})])
        self.assertEqual(self.codes(), [])

    def test_unmapped_tax_column_keeps_existing_taxes(self):
        ProductFactory.create(company=self.company_a, sku="IMP-1", sales_taxes=[self.vat])
        self.import_all([self.row(**{H_NAME: "Renamed"})])
        self.assertEqual(self.codes(), ["VAT18"])


class CompanyManyToManyWidgetTests(ImportTestCase):

    def setUp(self):
        super().setUp()
        self.vat = TaxFactory.create(company=self.company_a, name="VAT18")
        self.exc = TaxFactory.create(company=self.company_a, name="EXC10")
        self.widget = CompanyManyToManyWidget(Tax, self.company_a, field="name")

    def test_requires_a_company(self):
        with self.assertRaises(ValueError):
            CompanyManyToManyWidget(Tax, None)

    def test_blank_values_give_empty_list(self):
        for value in (None, "", "  ", " , ;"):
            with self.subTest(value=value):
                self.assertEqual(self.widget.clean(value), [])

    def test_clean_is_case_insensitive_deduped_and_ordered(self):
        self.assertEqual(self.widget.clean("exc10; VAT18,vat18"), [self.exc, self.vat])

    def test_unknown_code_raises_and_names_it(self):
        with self.assertRaisesMessage(ValueError, "NOPE"):
            self.widget.clean("VAT18,NOPE")

    def test_foreign_company_tax_is_unknown(self):
        TaxFactory.create(company=self.company_b, name="B-ONLY")
        with self.assertRaises(ValueError):
            self.widget.clean("B-ONLY")

    def test_render_is_sorted_and_comma_separated(self):
        product = ProductFactory.create(company=self.company_a,
                                        sales_taxes=[self.vat, self.exc])
        self.assertEqual(self.widget.render(product.sales_taxes), "EXC10,VAT18")
        self.assertEqual(self.widget.render(None), "")