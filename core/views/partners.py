
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from core.forms.partner_form import PartnerForm
from core.models import Partner
from core.utils.permissions import (
    require_core_permission,
    _core_permissions,
)
from core.utils import htmx_error, htmx_success
from core.utils.module import _render, _validation_errors


logger = logging.getLogger("core.partner")


MODULE = "settings"


# ============================================================
# CONFIGURATION
# ============================================================

SOURCE_URL = {
    "customers": "core:customers",
    "vendors": "core:vendors",
    "partners": "core:partners",

    "CUSTOMER": "core:customers",
    "VENDOR": "core:vendors",
    "PARTNER": "core:partners",
}


TEMPLATE_DETAIL_PARTIAL = (
    "core/settings/partners/partials/partner_detail_partial.html"
)

TEMPLATE_DETAIL_FULL = (
    "core/settings/partners/partner_detail.html"
)

TEMPLATE_LIST_PARTIAL = (
    "core/settings/partners/partials/partners_table.html"
)

TEMPLATE_LIST_FULL = (
    "core/settings/partners/partners_list.html"
)


PARTNER_TYPE_FILTER = {
    "CUSTOMER": ["CUSTOMER", "BOTH"],
    "VENDOR": ["VENDOR", "BOTH"],
    "PARTNER": None,
}


# ============================================================
# HELPERS
# ============================================================

def _back_url(request, default="core:partners"):

    source = request.GET.get("source")

    return reverse(
        SOURCE_URL.get(source, default)
    )


def _source_for(request, partner=None):
    """
    ?source= takes priority.

    Otherwise infer the source from the partner type.
    """

    source = request.GET.get("source")

    if source in SOURCE_URL:
        return source

    if partner is not None and partner.partner_type == "VENDOR":
        return "VENDOR"

    return "CUSTOMER"


def _detail_template(request):

    return (
        TEMPLATE_DETAIL_PARTIAL
        if request.headers.get("HX-Request")
        else TEMPLATE_DETAIL_FULL
    )


def _get_label(partner_type):

    if partner_type == "CUSTOMER":
        return "Customers"

    elif partner_type == "VENDOR":
        return "Vendors"

    return "Partners"


def _build_context(request, partners, partner_type):

    paginator = Paginator(partners, 10)

    page_obj = paginator.get_page(
        request.GET.get("page")
    )

    return {
        "summary": {
            "total_count": paginator.count,
        },

        "partners": page_obj,

        "source": partner_type,

        "list_url": reverse(
            SOURCE_URL[partner_type]
        ),

        "permissions": _core_permissions(request),
    }


# ============================================================
# EMPTY PARTNER FORM
# ============================================================

@login_required
@require_GET
def get_empty_partner_form(request):

    # --------------------------------------------------
    # CREATE PERMISSION
    # --------------------------------------------------

    require_core_permission(
        request,
        "core.add_partner",
    )

    # --------------------------------------------------
    # FORM
    # --------------------------------------------------

    form = PartnerForm(
        company=request.company,
    )

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    source = _source_for(request)

    context = {
        "form": form,

        "back_url": reverse(
            SOURCE_URL[source]
        ),

        "back_label": _get_label(source),

        "permissions": _core_permissions(request),
    }

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    return _render(
        request,
        _detail_template(request),
        context,
        default_module=MODULE,
    )


# ============================================================
# PARTNER DETAILS
# ============================================================

@login_required
@require_GET
def partners_details_view(request, partner_id):

    # --------------------------------------------------
    # VIEW PERMISSION
    # --------------------------------------------------

    require_core_permission(
        request,
        "core.view_partner",
    )

    # --------------------------------------------------
    # COMPANY-SCOPED PARTNER
    # --------------------------------------------------

    partner = get_object_or_404(
        Partner,
        id=partner_id,
        company=request.company,
    )

    # --------------------------------------------------
    # FORM
    # --------------------------------------------------

    form = PartnerForm(
        instance=partner,
        company=request.company,
    )

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    source = _source_for(
        request,
        partner,
    )

    context = {
        "partner": partner,

        "form": form,

        "back_url": reverse(
            SOURCE_URL[source]
        ),

        "back_label": _get_label(source),

        "permissions": _core_permissions(request),
    }

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    return _render(
        request,
        _detail_template(request),
        context,
        default_module=MODULE,
    )


# ============================================================
# EDIT PARTNER
# ============================================================

@login_required
@require_POST
def edit_partner_view(request, partner_id):

    # --------------------------------------------------
    # EDIT PERMISSION
    # --------------------------------------------------

    require_core_permission(
        request,
        "core.change_partner",
    )

    # --------------------------------------------------
    # COMPANY-SCOPED PARTNER
    # --------------------------------------------------

    partner = get_object_or_404(
        Partner,
        id=partner_id,
        company=request.company,
    )

    # --------------------------------------------------
    # FORM VALIDATION
    # --------------------------------------------------

    form = PartnerForm(
        request.POST,
        instance=partner,
        company=request.company,
    )

    if not form.is_valid():

        return htmx_error(
            request,
            form.errors,
            trigger={
                "PartnerFormValidationError": {
                    "errors": form.errors,
                }
            },
        )

    # --------------------------------------------------
    # UPDATE
    # --------------------------------------------------

    try:

        with transaction.atomic():

            partner = form.save()

        logger.info(
            "Partner updated successfully: "
            "partner_id=%s company_id=%s user_id=%s",
            partner.id,
            request.company.id,
            request.user.id,
        )

    except IntegrityError:

        errors = {
            "__all__": [
                "A partner with this name or Tax ID already exists."
            ]
        }

        return htmx_error(
            request,
            errors,
            trigger={
                "PartnerDuplicateError": {
                    "errors": errors,
                }
            },
        )

    except ValidationError as e:

        errors = _validation_errors(e)

        return htmx_error(
            request,
            errors,
            trigger={
                "PartnerValidationError": {
                    "errors": errors,
                }
            },
        )

    except Exception:

        logger.exception(
            "Unexpected error during partner update: "
            "partner_id=%s company_id=%s user_id=%s",
            partner_id,
            request.company.id,
            request.user.id,
        )

        return htmx_error(
            request,
            "Failed to update partner. An internal error occurred.",
            trigger={
                "PartnerServerError": {
                    "message": "Failed to update partner",
                }
            },
        )

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    return htmx_success(
        request,
        "Partner Updated Successfully.",
    )


# ============================================================
# PARTNER LIST ENDPOINTS
# ============================================================

@login_required
@require_GET
def get_all_partners(request):

    return get_partners(
        request,
        "PARTNER",
    )


@login_required
@require_GET
def get_customers_view(request):

    return get_partners(
        request,
        "CUSTOMER",
    )


@login_required
@require_GET
def get_vendors_view(request):

    return get_partners(
        request,
        "VENDOR",
    )


# ============================================================
# PARTNER LIST
# ============================================================

def get_partners(request, partner_type):

    # --------------------------------------------------
    # VIEW PERMISSION
    # --------------------------------------------------

    require_core_permission(
        request,
        "core.view_partner",
    )

    # --------------------------------------------------
    # COMPANY-SCOPED PARTNERS
    # --------------------------------------------------

    partners = (
        Partner.objects
        .filter(
            company=request.company,
        )
        .select_related(
            "payment_term",
            "supplier_payment_term",
            "account_receivable",
            "account_payable",
            "preferred_purchase_currency",
        )
        .order_by("name")
    )

    # --------------------------------------------------
    # PARTNER TYPE FILTER
    # --------------------------------------------------

    allowed_types = PARTNER_TYPE_FILTER.get(
        partner_type
    )

    if allowed_types:

        partners = partners.filter(
            partner_type__in=allowed_types
        )

    # --------------------------------------------------
    # SEARCH
    # --------------------------------------------------

    search_query = request.GET.get(
        "search_partner",
        "",
    ).strip()

    if search_query:

        partners = partners.filter(
            Q(name__icontains=search_query)
            | Q(phone__icontains=search_query)
            | Q(email__icontains=search_query)
            | Q(tax_id__icontains=search_query)
        )

    # --------------------------------------------------
    # STATUS FILTER
    # --------------------------------------------------

    status = request.GET.get("status")

    if status == "active":

        partners = partners.filter(
            is_active=True
        )

    elif status == "inactive":

        partners = partners.filter(
            is_active=False
        )

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    context = _build_context(
        request,
        partners,
        partner_type,
    )

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    template = (
        TEMPLATE_LIST_PARTIAL
        if request.headers.get("HX-Request")
        else TEMPLATE_LIST_FULL
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


# ============================================================
# CREATE PARTNER
# ============================================================

@login_required
@require_POST
def create_partner_view(request):

    # --------------------------------------------------
    # CREATE PERMISSION
    # --------------------------------------------------

    require_core_permission(
        request,
        "core.add_partner",
    )

    # --------------------------------------------------
    # FORM VALIDATION
    # --------------------------------------------------

    form = PartnerForm(
        request.POST,
        company=request.company,
    )

    form.instance.company = request.company

    if not form.is_valid():

        return htmx_error(
            request,
            form.errors,
            trigger={
                "PartnerFormValidationError": {
                    "errors": form.errors,
                }
            },
        )

    # --------------------------------------------------
    # CREATE
    # --------------------------------------------------

    try:

        with transaction.atomic():

            partner = form.save()

        logger.info(
            "Partner created successfully: "
            "partner_id=%s company_id=%s user_id=%s",
            partner.id,
            request.company.id,
            request.user.id,
        )

    except IntegrityError:

        errors = {
            "__all__": [
                "A partner with this name or Tax ID already exists."
            ]
        }

        return htmx_error(
            request,
            errors,
            trigger={
                "PartnerDuplicateError": {
                    "errors": errors,
                }
            },
        )

    except ValidationError as e:

        errors = _validation_errors(e)

        return htmx_error(
            request,
            errors,
            trigger={
                "PartnerValidationError": {
                    "errors": errors,
                }
            },
        )

    except Exception:

        logger.exception(
            "Unexpected error during partner creation: "
            "company_id=%s user_id=%s",
            request.company.id,
            request.user.id,
        )

        return htmx_error(
            request,
            "Failed to create partner. An internal error occurred.",
            trigger={
                "PartnerServerError": {
                    "message": "Failed to create partner",
                }
            },
        )

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    return htmx_success(
        request,
        "Partner Created Successfully.",
        trigger={
            "PartnerCreatedSuccess": {
                "message": "Partner Created successfully",
            }
        },
    )
