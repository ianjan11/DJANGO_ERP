"""
Export security tests (Django TestCase + unittest.mock, no pytest).

Run:  python manage.py test data_exchange.tests.test_export

Views are called directly through RequestFactory, so no middleware or URL
conf is needed apart from the `data_exchange:export_download` route that the
service reverses. Permissions are stubbed with `self.grant(...)`, so the tests
do not depend on your role system.

Data comes from your UserFactory, CompanyFactory and ProductFactory. Adjust the
three import paths in the "ADAPT" block to wherever those modules live.
"""
import csv
import io
import json
import os
import shutil
import tempfile
import time
from unittest import mock
from urllib.parse import unquote

import openpyxl
from django.contrib.auth.models import AnonymousUser
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.http import Http404, HttpResponse
from django.test import (
    RequestFactory,
    SimpleTestCase,
    TestCase,
    override_settings,
)

from data_exchange.exceptions import ExportError
from data_exchange.models import ExportProfile
from data_exchange.registry import RESOURCE_REGISTRY
from data_exchange.resources.inventory.product import ProductResource
from data_exchange.services.export_service import ExportService
from data_exchange.views import export as export_views
from data_exchange.views.export import (
    allowed_export_fields,
    export_download,
    export_modal_context,
    export_view,
)

from inventory.models import Product

# ── ADAPT: import paths of your factories ──────────────────────────────────
from tests.factories.company_factory import CompanyFactory
from tests.factories.product_factory import ProductFactory
from tests.factories.user_factory import UserFactory
# ───────────────────────────────────────────────────────────────────────────


RESOURCE_KEY = "products"
PERM_EXPORT = "inventory.export_product"
PERM_PRICING = ProductResource.EXPORT_FIELD_PERMISSIONS["default_price"]
PERM_COSTING = ProductResource.EXPORT_FIELD_PERMISSIONS["costing_method"]

REGISTRY_ENTRY = {
    "resource": ProductResource,
    "model": Product,
    "export_permission": PERM_EXPORT,
}


def fake_htmx_error(request, message, *args, **kwargs):
    """Stand-in for core.utils.htmx_error so tests don't depend on its format."""
    return HttpResponse(message, status=422)


# ── pure unit tests ────────────────────────────────────────────────────────

class NeutralizeTests(SimpleTestCase):

    def test_formula_prefixes_are_neutralized(self):
        for value in [
            '=HYPERLINK("http://evil","x")',
            "+1+1",
            "-2+3",
            "@SUM(1,1)",
            "\t=1+1",
            "\r=1+1",
            "\n=1+1",
            "-5 apples",
        ]:
            with self.subTest(value=value):
                self.assertEqual(ExportService._neutralize(value), "'" + value)

    def test_safe_values_are_untouched(self):
        for value in ["plain", "", "a=b", "5", "-5", "-5.00", "+12.5", None, 5, 1.5]:
            with self.subTest(value=value):
                self.assertEqual(ExportService._neutralize(value), value)


# ── DB tests ───────────────────────────────────────────────────────────────

class ExportTestCase(TestCase):

    def setUp(self):
        super().setUp()

        # private storage in a temp dir
        self._tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        ov = override_settings(STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
            "exports": {
                "BACKEND": "data_exchange.storage.PrivateExportStorage",
                "OPTIONS": {"location": self._tmp},
            },
        })
        ov.enable()
        self.addCleanup(ov.disable)

        cache.clear()

        # stubs
        self.granted = set()
        self._patch(
            "data_exchange.views.export.has_company_permission",
            side_effect=self._has_perm,
        )
        self._patch("data_exchange.views.export.htmx_error", side_effect=fake_htmx_error)
        self._patch(
            "data_exchange.services.export_service.htmx_error",
            side_effect=fake_htmx_error,
        )
        reg = mock.patch.dict(RESOURCE_REGISTRY, {RESOURCE_KEY: REGISTRY_ENTRY})
        reg.start()
        self.addCleanup(reg.stop)

        # data
        self.user_a = UserFactory.create()
        self.user_a2 = UserFactory.create()      # second user, same company
        self.user_b = UserFactory.create()
        self.company_a = CompanyFactory.create(self.user_a)
        self.company_b = CompanyFactory.create(self.user_b)
        self.product_a = ProductFactory.create(
            company=self.company_a, sku="A-1", name="Alpha"
        )
        self.product_b = ProductFactory.create(
            company=self.company_b, sku="B-1", name="Bravo"
        )

    # ── plumbing ──

    def _patch(self, target, **kw):
        p = mock.patch(target, **kw)
        p.start()
        self.addCleanup(p.stop)

    def _has_perm(self, *, user, company, permission):
        return (user.pk, company.pk, permission) in self.granted

    def grant(self, user, company, *perms):
        for p in perms:
            self.granted.add((user.pk, company.pk, p))

    def revoke(self, user, company, *perms):
        for p in perms:
            self.granted.discard((user.pk, company.pk, p))

    def _request(self, user, company, post=None):
        rf = RequestFactory()
        request = rf.post("/x/", post) if post is not None else rf.get("/x/")
        request.user = user
        request.company = company
        return request

    def export(
        self,
        user=None,
        company=None,
        ids=None,
        fields=("sku", "name"),
        fmt="xlsx",
        save_as="",
        key=RESOURCE_KEY,
    ):
        user = user or self.user_a
        company = company or self.company_a
        ids = [self.product_a.pk] if ids is None else ids
        request = self._request(user, company, {
            "ids": [str(i) for i in ids],
            "fields": list(fields),
            "format": fmt,
            "save_as": save_as,
        })
        return export_view(request, key)

    def download(self, token, user=None, company="default"):
        user = user or self.user_a
        company = self.company_a if company == "default" else company
        return export_download(self._request(user, company), token)

    # ── helpers ──

    @staticmethod
    def token_from(response):
        url = json.loads(response["HX-Trigger"])["ExportResponse"]["url"]
        return unquote(url.rstrip("/").rsplit("/", 1)[-1])

    @staticmethod
    def body(response):
        return b"".join(response.streaming_content)

    @staticmethod
    def parse(content, fmt):
        """-> list of rows (header first)."""
        if fmt == "csv":
            return list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
        ws = openpyxl.load_workbook(io.BytesIO(content)).active
        return [[c.value for c in row] for row in ws.iter_rows()]

    def export_and_read(self, fmt="xlsx", **kw):
        """Export, download as the same user, return parsed rows."""
        kw.setdefault("fmt", fmt)
        resp = self.export(**kw)
        self.assertEqual(resp.status_code, 204, getattr(resp, "content", b""))
        dl = self.download(
            self.token_from(resp),
            user=kw.get("user"),
            company=kw.get("company") or self.company_a,
        )
        return self.parse(self.body(dl), fmt)

    def export_files(self):
        try:
            _, files = storages["exports"].listdir(ExportService.EXPORT_DIR)
        except FileNotFoundError:
            return []
        return files

    def assertRejected(self, response, text=None):
        self.assertEqual(response.status_code, 422)
        if text:
            self.assertIn(text, response.content.decode())
        self.assertEqual(self.export_files(), [])


# ── generation: isolation, permissions, fields, caps ──────────────────────

class ExportViewTests(ExportTestCase):

    def setUp(self):
        super().setUp()
        self.grant(self.user_a, self.company_a, PERM_EXPORT)

    # company isolation
    def test_own_rows_export_ok(self):
        resp = self.export()
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(len(self.export_files()), 1)

    def test_foreign_company_ids_rejected(self):
        resp = self.export(ids=[self.product_b.pk])
        self.assertRejected(resp, "unavailable")

    def test_mixed_own_and_foreign_ids_rejected(self):
        resp = self.export(ids=[self.product_a.pk, self.product_b.pk])
        self.assertRejected(resp, "unavailable")

    def test_foreign_and_missing_ids_look_identical(self):
        foreign = self.export(ids=[self.product_b.pk])
        missing = self.export(ids=[999999])
        self.assertEqual(foreign.content, missing.content)
        self.assertEqual(foreign.status_code, missing.status_code)

    def test_foreign_ids_attempt_is_logged(self):
        with self.assertLogs("data_exchange.views.export", "WARNING"):
            self.export(ids=[self.product_b.pk])

    def test_malformed_ids_do_not_500(self):
        resp = self.export(ids=["not-a-pk", "1; DROP TABLE"])
        self.assertRejected(resp, "Invalid selection")

    def test_service_never_leaves_active_company(self):
        """Even if a caller passes a cross-company queryset."""
        request = self._request(self.user_a, self.company_a)
        resource = ProductResource(
            company=self.company_a, selected_export_fields=["sku"]
        )
        url = ExportService(request).generate(
            resource=resource,
            queryset=Product.objects.filter(
                pk__in=[self.product_a.pk, self.product_b.pk]
            ),
            filename=RESOURCE_KEY,
            resource_key=RESOURCE_KEY,
            file_format="csv",
        )
        token = unquote(url.rstrip("/").rsplit("/", 1)[-1])
        rows = self.parse(self.body(self.download(token)), "csv")
        self.assertEqual(rows, [["sku"], ["A-1"]])

    # permissions at generation
    def test_export_requires_permission(self):
        self.revoke(self.user_a, self.company_a, PERM_EXPORT)
        with self.assertRaises(PermissionDenied):
            self.export()
        self.assertEqual(self.export_files(), [])

    def test_permission_is_per_company(self):
        # user_a may export in A but not in B
        with self.assertRaises(PermissionDenied):
            self.export(company=self.company_b, ids=[self.product_b.pk])

    def test_no_active_company_denied(self):
        request = self._request(self.user_a, None, {"ids": ["1"], "fields": ["sku"]})
        with self.assertRaises(PermissionDenied):
            export_view(request, RESOURCE_KEY)

    def test_unknown_resource_404(self):
        with self.assertRaises(Http404):
            self.export(key="nope")

    def test_anonymous_redirected_to_login(self):
        request = RequestFactory().post("/x/", {})
        request.user = AnonymousUser()
        self.assertEqual(export_view(request, RESOURCE_KEY).status_code, 302)

    # sensitive fields
    def test_sensitive_fields_dropped_without_permission(self):
        rows = self.export_and_read(fields=["sku", "costing_method", "default_price"])
        self.assertEqual(rows[0], ["sku"])

    def test_only_sensitive_fields_requested_is_an_error(self):
        resp = self.export(fields=["costing_method"])
        self.assertRejected(resp, "at least one export field")

    def test_sensitive_fields_allowed_with_permission(self):
        self.grant(self.user_a, self.company_a, PERM_PRICING)
        rows = self.export_and_read(fields=["sku", "default_price", "costing_method"])
        self.assertEqual(rows[0], ["sku", "default_price"])   # costing still denied

    def test_unknown_and_duplicate_fields_ignored(self):
        rows = self.export_and_read(fields=["sku", "password", "sku", "name"])
        self.assertEqual(rows[0], ["sku", "name"])

    def test_only_selected_fields_in_headers_and_order_kept(self):
        rows = self.export_and_read(fields=["name", "sku"])
        self.assertEqual(rows[0], ["name", "sku"])
        self.assertEqual(rows[1], ["Alpha", "A-1"])

    def test_allowed_fields_helper(self):
        allowed = allowed_export_fields(self.user_a, self.company_a, ProductResource)
        self.assertIn("sku", allowed)
        self.assertNotIn("default_price", allowed)
        self.assertNotIn("costing_method", allowed)
        self.grant(self.user_a, self.company_a, PERM_COSTING)
        allowed = allowed_export_fields(self.user_a, self.company_a, ProductResource)
        self.assertIn("costing_method", allowed)
        self.assertNotIn("default_price", allowed)

    def test_bad_format_rejected(self):
        self.assertRejected(self.export(fmt="exe"), "Unsupported")

    # caps and rate limit
    def test_view_row_cap(self):
        extra = ProductFactory.create_batch(2, company=self.company_a)
        ids = [self.product_a.pk] + [p.pk for p in extra]
        with mock.patch.object(ExportService, "MAX_ROWS", 2):
            self.assertRejected(self.export(ids=ids), "limited to 2")

    def test_service_row_cap(self):
        ProductFactory.create_batch(2, company=self.company_a)
        request = self._request(self.user_a, self.company_a)
        resource = ProductResource(company=self.company_a, selected_export_fields=["sku"])
        with mock.patch.object(ExportService, "MAX_ROWS", 2):
            with self.assertRaises(ExportError):
                ExportService(request).generate(
                    resource=resource,
                    queryset=Product.objects.filter(company=self.company_a),
                    filename=RESOURCE_KEY,
                    resource_key=RESOURCE_KEY,
                )
        self.assertEqual(self.export_files(), [])

    def test_rate_limit(self):
        with mock.patch.object(export_views, "RATE_LIMIT", 2):
            self.assertEqual(self.export().status_code, 204)
            self.assertEqual(self.export().status_code, 204)
            third = self.export()
        self.assertEqual(third.status_code, 422)
        self.assertIn("Too many", third.content.decode())

    # templates / profiles
    def test_profile_saved_only_after_success(self):
        self.export(ids=[self.product_b.pk], save_as="Sneaky")        # rejected
        self.assertEqual(ExportProfile.objects.count(), 0)

        self.export(save_as="Monthly")                                # ok
        profile = ExportProfile.objects.get()
        self.assertEqual(profile.name, "Monthly")
        self.assertEqual(profile.company, self.company_a)
        self.assertEqual(profile.user, self.user_a)
        self.assertEqual(profile.fields, ["sku", "name"])

    def test_modal_context_filters_templates_and_stale_profiles(self):
        ExportProfile.objects.create(
            company=self.company_a, user=self.user_a, resource_key=RESOURCE_KEY,
            name="Stale", fields=["sku", "costing_method"], file_format="csv",
        )
        request = self._request(self.user_a, self.company_a)
        with mock.patch.object(export_views, "reverse", return_value="/x/"):
            ctx = export_modal_context(request, RESOURCE_KEY)

        names = [f["name"] for f in ctx["fields"]]
        self.assertNotIn("default_price", names)
        self.assertNotIn("costing_method", names)

        templates = ctx["template_data"]["templates"]
        self.assertNotIn("default_price", templates["all"]["fields"])
        self.assertNotIn("costing_method", templates["inventory"]["fields"])
        self.assertNotIn("default_price", templates["pricing"]["fields"])
        stale = next(v for k, v in templates.items() if k.startswith("user:"))
        self.assertEqual(stale["fields"], ["sku"])

    def test_modal_context_hides_other_users_profiles(self):
        ExportProfile.objects.create(
            company=self.company_a, user=self.user_a2, resource_key=RESOURCE_KEY,
            name="Not yours", fields=["sku"], file_format="csv",
        )
        request = self._request(self.user_a, self.company_a)
        with mock.patch.object(export_views, "reverse", return_value="/x/"):
            ctx = export_modal_context(request, RESOURCE_KEY)
        self.assertEqual(ctx["user_templates"], [])

    # audit
    def test_export_is_logged(self):
        with self.assertLogs("data_exchange.services.export_service", "INFO") as cm:
            self.export()
        line = cm.output[0]
        self.assertIn(f"company={self.company_a.pk}", line)
        self.assertIn(f"user={self.user_a.pk}", line)
        self.assertIn("rows=1", line)


# ── download ───────────────────────────────────────────────────────────────

class DownloadTests(ExportTestCase):

    def setUp(self):
        super().setUp()
        self.grant(self.user_a, self.company_a, PERM_EXPORT)
        resp = self.export(fmt="csv")
        self.assertEqual(resp.status_code, 204)
        self.token = self.token_from(resp)

    def _payload(self, **overrides):
        data = {
            "path": f"{ExportService.EXPORT_DIR}forged.csv",
            "filename": "x.csv",
            "format": "csv",
            "resource_key": RESOURCE_KEY,
            "company_id": str(self.company_a.pk),
            "user_id": str(self.user_a.pk),
        }
        data.update(overrides)
        return data

    def test_owner_can_download(self):
        resp = self.download(self.token)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "text/csv; charset=utf-8")
        self.assertEqual(resp["Cache-Control"], "private, no-store")
        self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
        self.assertIn("attachment", resp["Content-Disposition"])
        self.assertTrue(self.body(resp).decode("utf-8-sig").startswith("sku,name"))

    def test_download_is_single_use(self):
        self.download(self.token)
        with self.assertRaises(Http404):
            self.download(self.token)
        self.assertEqual(self.export_files(), [])

    def test_other_user_same_company_404(self):
        self.grant(self.user_a2, self.company_a, PERM_EXPORT)
        with self.assertRaises(Http404):
            self.download(self.token, user=self.user_a2)
        self.assertEqual(len(self.export_files()), 1)    # not consumed

    def test_same_user_other_company_404(self):
        self.grant(self.user_a, self.company_b, PERM_EXPORT)
        with self.assertRaises(Http404):
            self.download(self.token, company=self.company_b)

    def test_other_company_user_404(self):
        self.grant(self.user_b, self.company_b, PERM_EXPORT)
        with self.assertRaises(Http404):
            self.download(self.token, user=self.user_b, company=self.company_b)

    def test_no_active_company_404(self):
        with self.assertRaises(Http404):
            self.download(self.token, company=None)

    def test_tampered_token_404(self):
        bad = self.token[:-1] + ("A" if self.token[-1] != "A" else "B")
        with self.assertRaises(Http404):
            self.download(bad)

    def test_wrong_salt_404(self):
        forged = signing.dumps(self._payload(), salt="something.else")
        with self.assertRaises(Http404):
            self.download(forged)

    def test_expired_token_404(self):
        with mock.patch.object(ExportService, "TOKEN_MAX_AGE", -1):
            with self.assertRaises(Http404):
                self.download(self.token)

    def test_permission_revoked_before_download_404(self):
        self.revoke(self.user_a, self.company_a, PERM_EXPORT)
        with self.assertRaises(Http404):
            self.download(self.token)

    def test_anonymous_redirected_to_login(self):
        request = RequestFactory().get("/x/")
        request.user = AnonymousUser()
        self.assertEqual(export_download(request, self.token).status_code, 302)

    def test_validly_signed_path_outside_export_dir_404(self):
        storage = storages["exports"]
        storage.save("secrets/x.txt", ContentFile(b"secret"))
        forged = signing.dumps(
            self._payload(path="secrets/x.txt"), salt=ExportService.TOKEN_SALT
        )
        with self.assertRaises(Http404):
            self.download(forged)
        self.assertTrue(storage.exists("secrets/x.txt"))

    def test_unknown_resource_in_token_404(self):
        forged = signing.dumps(
            self._payload(resource_key="gone"), salt=ExportService.TOKEN_SALT
        )
        with self.assertRaises(Http404):
            self.download(forged)

    def test_download_is_logged(self):
        with self.assertLogs("data_exchange.views.export", "INFO") as cm:
            self.download(self.token)
        self.assertIn(f"user={self.user_a.pk}", cm.output[0])


# ── formula injection ──────────────────────────────────────────────────────

class FormulaInjectionTests(ExportTestCase):

    PAYLOADS = [
        '=HYPERLINK("http://evil","x")',
        "+1+1",
        "-2+3",
        "@SUM(1,1)",
        "\t=1+1",
    ]

    def setUp(self):
        super().setUp()
        self.grant(self.user_a, self.company_a, PERM_EXPORT)
        self.products = [
            ProductFactory.create(company=self.company_a, sku=f"F-{i}", name=p)
            for i, p in enumerate(self.PAYLOADS)
        ]
        self.safe_number = ProductFactory.create(
            company=self.company_a, sku="F-NUM", name="-5.00"
        )
        self.ids = [p.pk for p in self.products] + [self.safe_number.pk]

    def test_csv_values_are_neutralized(self):
        rows = self.export_and_read("csv", ids=self.ids)
        by_sku = {r[0]: r[1] for r in rows[1:]}
        for i, payload in enumerate(self.PAYLOADS):
            with self.subTest(payload=payload):
                self.assertEqual(by_sku[f"F-{i}"], "'" + payload)
        self.assertEqual(by_sku["F-NUM"], "-5.00")

    def test_xlsx_values_are_not_formulas(self):
        resp = self.export(fmt="xlsx", ids=self.ids)
        token = self.token_from(resp)
        content = self.body(self.download(token))
        ws = openpyxl.load_workbook(io.BytesIO(content)).active

        for row in ws.iter_rows(min_row=2):
            sku_cell, name_cell = row[0], row[1]
            with self.subTest(sku=sku_cell.value):
                self.assertNotEqual(name_cell.data_type, "f")
                if sku_cell.value == "F-NUM":
                    self.assertEqual(name_cell.value, "-5.00")
                else:
                    self.assertTrue(str(name_cell.value).startswith("'"))


# ── storage and purge ──────────────────────────────────────────────────────

class StorageTests(ExportTestCase):

    def setUp(self):
        super().setUp()
        self.grant(self.user_a, self.company_a, PERM_EXPORT)

    def test_exports_storage_has_no_public_url(self):
        with self.assertRaises(ValueError):
            storages["exports"].url("data_exchange/exports/x.csv")

    def test_file_lands_in_private_storage_only(self):
        token = self.token_from(self.export(fmt="csv"))
        path = signing.loads(token, salt=ExportService.TOKEN_SALT)["path"]
        self.assertTrue(storages["exports"].exists(path))
        self.assertFalse(storages["default"].exists(path))
        self.assertTrue(path.startswith(ExportService.EXPORT_DIR))

    def test_purge_removes_only_old_files(self):
        storage = storages["exports"]
        old = storage.save(f"{ExportService.EXPORT_DIR}old.csv", ContentFile(b"x"))
        new = storage.save(f"{ExportService.EXPORT_DIR}new.csv", ContentFile(b"x"))
        long_ago = time.time() - ExportService.PURGE_AGE - 60
        os.utime(storage.path(old), (long_ago, long_ago))

        ExportService.purge_expired()

        self.assertFalse(storage.exists(old))
        self.assertTrue(storage.exists(new))

    def test_purge_with_no_directory_is_a_noop(self):
        ExportService.purge_expired()          # must not raise

    def test_purge_age_exceeds_token_lifetime(self):
        self.assertGreater(ExportService.PURGE_AGE, ExportService.TOKEN_MAX_AGE)