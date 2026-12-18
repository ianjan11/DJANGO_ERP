import csv
import json
import json as _json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.http.response import Http404
from django.shortcuts import render
from django.urls.base import reverse
from django.views.decorators.http import require_POST, require_GET

from core.utils import htmx_error
from core.utils.company_roles import has_company_permission
from core.utils.module import _render
from data_exchange.importers import MappingError
from data_exchange.models.import_batch import ImportBatch
from data_exchange.registry import RESOURCE_REGISTRY
from data_exchange.services.import_service import ImportService, ImportServiceError
from data_exchange.utils.blank_template import get_blank_export_templates

TEMPLATE = "data_exchange/import_mapping.html"


def _back_url(resource_key):
    name = (RESOURCE_REGISTRY.get(resource_key) or {}).get("back_url_name")
    return reverse(name) if name else None


def _view_opts(request):
    src = request.POST if request.method == "POST" else request.GET
    try:
        page = max(int(src.get("page", 1)), 1)
    except ValueError:
        page = 1
    return src.get("filter"), page




def _render_import(request, service, batch, notify=None):
    flt, page = _view_opts(request)
    context = service.describe(batch, flt, page)
    context["back_url"] = _back_url(batch.resource_key)
    response = render(request, TEMPLATE, context)
    if notify:
        response["HX-Trigger"] = _json.dumps({"showNotification": notify})
    return response


def _fail(request, exc):
    if isinstance(exc, MappingError):
        return htmx_error(request, " ".join(exc.errors))
    return htmx_error(request, str(exc))


@login_required
@require_POST
def import_upload(request, resource_key):
    service = ImportService(request)
    try:
        batch = service.upload(request.FILES.get("file"), resource_key)
        return _render_import(request, service, batch)
    except ValueError as exc:                    # ImportServiceError / MappingError
        return _fail(request, exc)


@login_required
@require_GET
def import_mapping(request, batch_id):
    service = ImportService(request)
    try:
        return _render_import(request, service, service.get_batch(batch_id))
    except ValueError as exc:
        return _fail(request, exc)


@login_required
@require_POST
def import_test(request, batch_id):
    service = ImportService(request)
    try:
        raw = request.POST.get("mapping")
        if raw:
            try:
                mapping = json.loads(raw)
            except json.JSONDecodeError:
                raise ImportServiceError("Invalid mapping payload.")
            service.save_mapping(batch_id, mapping)
        batch = service.test(batch_id)
        ok = batch.status == ImportBatch.Status.TESTED
        return _render_import(request, service, batch, {
            "message": "Test passed. Review the data, then complete the import." if ok
                       else "Test found problems. Fix the mapping or the file.",
            "level": "success" if ok else "warning",
        })
    except ValueError as exc:
        return _fail(request, exc)


@login_required
@require_POST
def import_execute(request, batch_id):
    service = ImportService(request)
    try:
        confirmed = request.POST.get("confirm") in ("1", "on", "true")
        batch = service.execute(batch_id, confirmed=confirmed)
        ok = batch.status == ImportBatch.Status.COMPLETED
        return _render_import(request, service, batch, {
            "message": "Import completed." if ok else "Import failed. Nothing was changed.",
            "level": "success" if ok else "error",
        })
    except ValueError as exc:
        return _fail(request, exc)


@login_required
@require_POST
def import_cancel(request, batch_id):
    service = ImportService(request)
    try:
        batch = service.cancel(batch_id)
        return render(request, "data_exchange/import_cancelled.html",
                      {"back_url": _back_url(batch.resource_key)})
    except ValueError as exc:
        return _fail(request, exc)



LINE_ACTIONS = {"exclude", "include", "reset"}


@login_required
@require_POST
def import_line(request, batch_id, line_id, action):
    """Edit / exclude / include / reset one staged row, then redraw the step."""
    service = ImportService(request)
    try:
        if action == "edit":
            batch = service.edit_line(batch_id, line_id,
                                      request.POST.get("field", ""), request.POST.get("value", ""))
        elif action in LINE_ACTIONS:
            batch = getattr(service, f"{action}_line")(batch_id, line_id)
        else:
            raise ImportServiceError("Unknown action.")
        return _render_import(request, service, batch)
    except ValueError as exc:
        return _fail(request, exc)


@login_required
@require_POST
def import_exclude_errors(request, batch_id):
    service = ImportService(request)
    try:
        return _render_import(request, service, service.exclude_error_lines(batch_id))
    except ValueError as exc:
        return _fail(request, exc)


def _csv_safe(value):
    text = str(value or "")
    probe = text.lstrip(" \t\r\n")
    if probe.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


@login_required
@require_GET
def import_errors_csv(request, batch_id):
    service = ImportService(request)
    try:
        header, rows = service.error_report(batch_id)
    except ValueError as exc:
        return HttpResponse(str(exc), status=400, content_type="text/plain")
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="import_errors.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(header)
    for row in rows:
        writer.writerow([_csv_safe(c) for c in row])
    return response


@login_required
@require_GET
def import_page(request, resource_key):
    config = RESOURCE_REGISTRY.get(resource_key)

    if config is None:
        raise Http404("Import resource not found.")

    perm = config.get("import_permission")
    if not has_company_permission(request.user, company=request.company, permission=perm):
        raise PermissionDenied

    blank_templates= get_blank_export_templates(resource_cls = config["resource"])

    context = {
        "resource_key": resource_key,
        "label": config["label"],
        "back_url": _back_url(resource_key),
        "blank_templates": blank_templates,
    }

    # htmx 4: no history cache, so Back/Forward re-fetches this URL. Serve the full
    # page for history restores and for HX-Request-Type: full; partial otherwise.
    headers = request.headers
    is_partial = (
        bool(headers.get("HX-Request"))
        and not headers.get("HX-History-Restore-Request")
        and headers.get("HX-Request-Type", "partial") != "full"
    )
    template = (
        "data_exchange/import_partial.html"
        if is_partial
        else "data_exchange/import_page.html"      # (a trailing comma here made it a tuple)
    )

    return _render(request, template, context, default_module=config.get("module"))