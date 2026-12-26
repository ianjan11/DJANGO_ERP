from django.apps import apps
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET

from documents.services.pdf_service import PDFService
from documents.services.share import make_token, max_age, read_token
from documents.services.source_resolver import assert_can_view, get_document, get_source_config


def _active_company(request):
    company = getattr(request, "company", None)
    if company is None:
        raise PermissionDenied("No active company selected.")
    return company


def _pdf_response(result, *, download=False, shared=False):
    response = HttpResponse(result.content, content_type="application/pdf")
    disposition = "attachment" if download else "inline"
    response["Content-Disposition"] = f'{disposition}; filename="{result.filename}"'
    response["Cache-Control"] = "private, no-store"
    if shared:
        response["X-Robots-Tag"] = "noindex, nofollow"
        response["Referrer-Policy"] = "no-referrer"
    return response


@login_required
@require_GET
@xframe_options_sameorigin   # lets the share modal embed the PDF in an iframe (same origin only)
def generate_pdf(request, source, pk):
    company = _active_company(request)
    assert_can_view(request.user, get_source_config(source), company)

    result = PDFService.generate(
        company=company, source=source, pk=pk,
        base_url=request.build_absolute_uri("/"),
    )
    return _pdf_response(result, download=request.GET.get("download") == "1")


@login_required
@require_GET
def share_link(request, source, pk):
    """Issue a signed, expiring public link. JSON: {url, title, filename, expires_days}."""
    company = _active_company(request)
    config = get_source_config(source)
    assert_can_view(request.user, config, company)
    if not config.get("shareable"):
        raise Http404("This document type cannot be shared.")

    get_document(company, source, pk)   # 404 if it isn't in the user's company

    token = make_token(source=source, pk=pk, company=company)
    return JsonResponse({
        "url": request.build_absolute_uri(reverse("documents:shared_pdf", args=[token])),
        "title": f"{config['label']} from {company.name}",
        "expires_days": max(1, max_age() // 86400),
    })


@require_GET
def shared_pdf(request, token):
    """Public (no login). The signed token carries source, pk and company; nothing else is trusted."""
    try:
        payload = read_token(token)
    except signing.SignatureExpired:
        return HttpResponse("This link has expired. Please ask the sender for a new one.",
                            status=410, content_type="text/plain")
    except signing.BadSignature:
        raise Http404

    try:
        source, pk, company_id = payload["s"], int(payload["p"]), payload["c"]
    except (KeyError, TypeError, ValueError):
        raise Http404

    config = get_source_config(source)
    if not config.get("shareable"):
        raise Http404

    Company = apps.get_model("core", "Company")
    try:
        company = Company.objects.get(pk=company_id)
    except Company.DoesNotExist:
        raise Http404

    result = PDFService.generate(
        company=company, source=source, pk=pk,
        base_url=request.build_absolute_uri("/"),
    )
    return _pdf_response(result, shared=True)