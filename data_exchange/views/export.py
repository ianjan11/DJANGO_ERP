# data_exchange/views/export.py
import io
import logging

import tablib
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import FileResponse, Http404
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from core.utils import htmx_error
from core.utils.company_roles import has_company_permission
from data_exchange.models import ExportProfile
from data_exchange.registry import RESOURCE_REGISTRY
from data_exchange.services.export_service import ExportService

logger = logging.getLogger(__name__)

RATE_LIMIT = 10      # exports per user ...
RATE_WINDOW = 60     # ... per this many seconds


# ── helpers ────────────────────────────────────────────────────────────────

def allowed_export_fields(user, company, resource_cls):
    """
    {name: label} of the fields this user may export.
    Used by the modal, saved templates AND the POST handler, so a template
    or stale ExportProfile can never re-introduce a forbidden field.
    """
    extra = getattr(resource_cls, "EXPORT_FIELD_PERMISSIONS", {})
    return {
        name: label
        for name, label in resource_cls.EXPORT_FIELDS.items()
        if name not in extra
        or has_company_permission(
            user=user, company=company, permission=extra[name]
        )
    }


def allowed_import_template_fields(user, company, importer_cls, names):
    """Drop template columns the user may not import (FIELD_PERMISSIONS)."""
    perms = getattr(importer_cls, "FIELD_PERMISSIONS", {})
    return [
        n for n in names
        if n not in perms
        or has_company_permission(
            user=user, company=company, permission=perms[n]
        )
    ]


def _rate_limited(user):
    key = f"data_exchange:export_rate:{user.pk}"
    if cache.add(key, 1, RATE_WINDOW):
        return False
    try:
        return cache.incr(key) > RATE_LIMIT
    except ValueError:                      # key expired between add and incr
        cache.set(key, 1, RATE_WINDOW)
        return False


def export_modal_context(request, resource_key):
    """Context for export.html, filtered by what the user may export."""
    config = RESOURCE_REGISTRY[resource_key]
    resource_cls = config["resource"]
    company = request.company
    allowed = allowed_export_fields(request.user, company, resource_cls)

    def clean(names):
        if names is None:
            return list(allowed)
        return [n for n in names if n in allowed]

    templates, system_templates, user_templates = {}, [], []

    for key, t in resource_cls.EXPORT_TEMPLATES.items():
        if t.get("blank"):          # blank import templates are not data exports
            continue
        system_templates.append({"id": key, "label": t["label"]})
        templates[key] = {"fields": clean(t["fields"]), "format": t["format"]}

    profiles = ExportProfile.objects.filter(
        company=company, user=request.user, resource_key=resource_key
    ).order_by("name")
    for p in profiles:
        tid = f"user:{p.pk}"
        user_templates.append({"id": tid, "label": p.name})
        templates[tid] = {"fields": clean(p.fields), "format": p.file_format}

    initial = resource_cls.DEFAULT_EXPORT_TEMPLATE

    return {
        "label": config.get("label", resource_key.replace("_", " ").title()),
        "export_url": reverse(
            "data_exchange:export", kwargs={"resource_key": resource_key}
        ),
        "fields": [{"name": n, "label": l} for n, l in allowed.items()],
        "system_templates": system_templates,
        "user_templates": user_templates,
        "initial": initial,
        "template_data": {"templates": templates, "initial": initial},
    }


def export_import_template(request, resource_key, config, company):
    resource_cls = config["resource"]
    importer_cls = config.get("importer")

    if importer_cls is None:
        return htmx_error(request, "No importer is configured.")

    template_id = request.POST.get("template_id", "")
    if not template_id.startswith("blank:"):
        return htmx_error(request, "Invalid import template.")

    template_key = template_id.removeprefix("blank:")
    template = resource_cls.EXPORT_TEMPLATES.get(template_key)
    if not template or not template.get("blank"):
        return htmx_error(request, "Import template not found.")

    fields = template.get("fields")
    if fields is None:
        fields = list(resource_cls.EXPORT_FIELDS)

    # Only fields the importer will actually read (same rules as
    # BaseImporter.get_fields: not readonly, not excluded).
    importable = {
        name
        for name, cfg in importer_cls.FIELD_MAPPINGS.items()
        if not cfg.get("readonly", False)
        and name not in importer_cls.EXCLUDED_FIELDS
    }
    fields = [
        n for n in fields
        if n in importable and n in resource_cls.EXPORT_FIELDS
    ]

    # Hide columns this user is not allowed to import.
    fields = allowed_import_template_fields(
        request.user, company, importer_cls, fields
    )

    if not fields:
        return htmx_error(
            request, "This template has no fields supported by the importer."
        )

    # Importer labels, so the mapping step auto-matches every column.
    headers = [importer_cls.FIELD_MAPPINGS[n]["label"] for n in fields]

    return ExportService(request).export_dataset(
        dataset=tablib.Dataset(headers=headers),
        filename=f"{resource_key}_import_template",
        resource_key=resource_key,
        file_format=template.get("format", "xlsx"),
    )


# ── views ──────────────────────────────────────────────────────────────────

@login_required
@require_POST
def export_view(request, resource_key):
    config = RESOURCE_REGISTRY.get(resource_key)
    if config is None:
        raise Http404

    company = getattr(request, "company", None)
    if company is None:
        raise PermissionDenied("No active company selected.")

    action = request.POST.get("action", "export")

    # ── blank import template ──
    if action == "import_template":
        if not has_company_permission(
            user=request.user, company=company,
            permission=config["import_permission"],
        ):
            raise PermissionDenied

        if _rate_limited(request.user):
            return htmx_error(request, "Too many exports. Please wait a minute.")

        return export_import_template(
            request=request,
            resource_key=resource_key,
            config=config,
            company=company,
        )

    # ── data export ──
    if not has_company_permission(
        user=request.user, company=company,
        permission=config["export_permission"],
    ):
        raise PermissionDenied

    if _rate_limited(request.user):
        return htmx_error(request, "Too many exports. Please wait a minute.")

    resource_cls = config["resource"]
    model = config["model"]
    allowed = allowed_export_fields(request.user, company, resource_cls)

    # rows
    # rows
    scope = request.POST.get("scope", "selected")
    queryset = model.objects.filter(company=company)

    if scope == "selected":
        raw_ids = list(dict.fromkeys(request.POST.getlist("ids")))
        if not raw_ids:
            return htmx_error(request, "Select at least one row to export.")
        if len(raw_ids) > ExportService.MAX_ROWS:
            return htmx_error(
                request, f"Export is limited to {ExportService.MAX_ROWS} rows."
            )
        try:
            pk_field = model._meta.pk
            ids = list(dict.fromkeys(pk_field.to_python(i) for i in raw_ids))
        except (ValidationError, ValueError, TypeError):
            return htmx_error(request, "Invalid selection.")

        queryset = queryset.filter(pk__in=ids)
        # Same message for foreign and non-existent ids: no tenant probing.
        if queryset.count() != len(ids):
            logger.warning(
                "Export rejected, ids not in company | company=%s | user=%s | "
                "resource=%s | requested=%s",
                company.pk, request.user.pk, resource_key, len(ids),
            )
            return htmx_error(request, "Some selected rows are unavailable.")
    elif scope != "all":
        return htmx_error(request, "Invalid export scope.")

    # fields: keep the user's order, drop unknown / duplicate / forbidden
    fields = []
    for name in request.POST.getlist("fields"):
        if name in allowed and name not in fields:
            fields.append(name)
    if not fields:
        return htmx_error(request, "Select at least one export field.")

    file_format = (request.POST.get("format") or "xlsx").lower()
    if file_format not in ExportService.FORMATS:
        return htmx_error(request, "Unsupported file type.")

    queryset = (
        queryset
        .select_related(*config.get("select_related", ()))
        .prefetch_related(*config.get("prefetch_related", ()))
        .order_by(*config.get("ordering", ("pk",)))
    )

    resource = resource_cls(company=company, selected_export_fields=fields)

    response = ExportService(request).export(
        resource=resource,
        queryset=queryset,
        filename=resource_key,
        file_format=file_format,
        resource_key=resource_key,
    )

    # Only remember the selection once the export actually succeeded.
    save_as = (request.POST.get("save_as") or "").strip()[:100]
    if save_as and response.status_code == 204:
        ExportProfile.objects.update_or_create(
            company=company,
            user=request.user,
            resource_key=resource_key,
            name=save_as,
            defaults={"fields": fields, "file_format": file_format},
        )

    return response


@login_required
@require_GET
def export_download(request, token):
    company = getattr(request, "company", None)
    try:
        data = signing.loads(
            token,
            salt=ExportService.TOKEN_SALT,
            max_age=ExportService.TOKEN_MAX_AGE,
        )  # SignatureExpired is a BadSignature subclass

        if (
            company is None
            or data["user_id"] != str(request.user.pk)
            or data["company_id"] != str(company.pk)
        ):
            raise signing.BadSignature("Wrong owner.")

        path = data["path"]
        if not path.startswith(ExportService.EXPORT_DIR) or ".." in path:
            raise signing.BadSignature("Bad path.")

        config = RESOURCE_REGISTRY[data["resource_key"]]
        perm_key = (
            "import_permission"
            if data.get("operation") == "import_template"
            else "export_permission"
        )
        if not has_company_permission(
            user=request.user, company=company, permission=config[perm_key],
        ):
            raise signing.BadSignature("Permission revoked.")

        format_config = ExportService.FORMATS[data["format"]]

        storage = ExportService.get_storage()
        with storage.open(path, "rb") as f:
            content = f.read()
        storage.delete(path)                    # single use

        logger.info(
            "Export downloaded | company=%s | user=%s | resource=%s",
            company.pk, request.user.pk, data["resource_key"],
        )

        response = FileResponse(
            io.BytesIO(content),
            as_attachment=True,
            filename=data["filename"],
            content_type=format_config["content_type"],
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    except (signing.BadSignature, KeyError, OSError, ValueError):
        raise Http404("Export file is unavailable.")



