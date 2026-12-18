import logging
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_POST
from core.forms.company_form import CompanyForm
from core.models import Company
from core.utils.permissions import (
    require_core_permission,
    _core_permissions,
)
from core.utils import htmx_error, htmx_success
from core.utils.module import _module, _render
from users.models import CompanyMembership
from users.services.company_bootstrap import assign_owner_roles

logger = logging.getLogger("core.company")

MODULE = "settings"


# ============================================================
# COMPANY LIST
# ============================================================

@login_required
def company_list(request):

    # --------------------------------------------------
    # VIEW PERMISSION
    # --------------------------------------------------

    require_core_permission(
        request,
        "core.view_company",
    )

    # --------------------------------------------------
    # COMPANY MEMBERSHIPS
    # --------------------------------------------------

    memberships = (
        CompanyMembership.objects
        .filter(
            user=request.user,
            is_active=True,
        )
        .select_related("company")
        .order_by("company__name")
    )

    companies = [
        membership.company
        for membership in memberships
    ]

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    context = {
        "companies": companies,
        "permissions": _core_permissions(request),
    }

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    template = (
        "core/settings/company/partials/company_list_partial.html"
        if request.headers.get("HX-Request")
        else "core/settings/company/company_list.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )

# ============================================================
# EMPTY COMPANY FORM
# ============================================================
@login_required
def get_empty_company_form(request):

    # --------------------------------------------------
    # CREATE PERMISSION
    # --------------------------------------------------

    require_core_permission(
        request,
        "core.add_company",
    )

    # --------------------------------------------------
    # FORM
    # --------------------------------------------------

    company_form = CompanyForm(
        user=request.user,
    )

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    context = {
        "company_form": company_form,
        "form_context": "settings",
        "back_url": reverse("core:company_list"),
        "back_label": "Companies",
        "create_url": reverse("core:company_create"),
        "permissions": _core_permissions(request),
    }

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    template = (
        "core/settings/company/partials/company_detail_partial.html"
        if request.headers.get("HX-Request")
        else "core/settings/company/company_detail.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


# ============================================================
# COMPANY DETAILS
# ============================================================
@login_required
def company_details(request, company_id):

    # --------------------------------------------------
    # VIEW PERMISSION
    # --------------------------------------------------

    require_core_permission(
        request,
        "core.view_company",
    )

    user = request.user

    # --------------------------------------------------
    # USER COMPANY MEMBERSHIPS
    # --------------------------------------------------

    memberships = user.company_memberships.all()

    company = get_object_or_404(
        Company.objects.filter(
            pk__in=memberships.values_list(
                "company_id",
                flat=True,
            )
        ),
        pk=company_id,
    )

    # --------------------------------------------------
    # FORM
    # --------------------------------------------------

    company_form = CompanyForm(
        instance=company,
        user=user,
    )

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    context = {
        "company_form": company_form,
        "form_context": "settings",
        "back_url": reverse("core:company_list"),
        "back_label": "Companies",
        "permissions": _core_permissions(request),
    }

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    template = (
        "core/settings/company/partials/company_detail_partial.html"
        if request.headers.get("HX-Request")
        else "core/settings/company/company_detail.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )

# ============================================================
# CREATE COMPANY
# ============================================================

@login_required
@require_POST
def company_create_view(request):

    # --------------------------------------------------
    # CREATE PERMISSION
    # --------------------------------------------------

    require_core_permission(
        request,
        "core.add_company",
    )

    # --------------------------------------------------
    # FORM VALIDATION
    # --------------------------------------------------

    form = CompanyForm(
        request.POST,
        user=request.user,
    )

    if not form.is_valid():
        return htmx_error(
            request,
            {
                field: [str(error) for error in errors]
                for field, errors in form.errors.items()
            },
        )

    # --------------------------------------------------
    # CREATE
    # --------------------------------------------------

    try:
        with transaction.atomic():

            company = form.save()

            assign_owner_roles(request.user, company)


        logger.info(
            "Company created successfully: company_id=%s user_id=%s",
            company.id,
            request.user.id,
        )

        return htmx_success(
            request,
            "Company successfully created.",
            redirect_url= reverse("core:company_details", args=[company.id]),
            target="#settings-display"
        )

    except ValidationError as e:

        errors = (
            e.message_dict
            if hasattr(e, "message_dict")
            else {"__all__": e.messages}
        )

        return htmx_error(
            request,
            errors,
        )

    except Exception:

        logger.exception(
            "Unexpected error while creating company: user_id=%s",
            request.user.id,
        )

        return htmx_error(
            request,
            "Failed to create company due to an internal server error.",
        )


# ============================================================
# EDIT COMPANY
# ============================================================

@login_required
@require_POST
def company_edit_view(request, company_id):

    # --------------------------------------------------
    # EDIT PERMISSION
    # --------------------------------------------------

    require_core_permission(
        request,
        "core.change_company",
    )

    user = request.user

    # --------------------------------------------------
    # USER COMPANY MEMBERSHIPS
    # --------------------------------------------------

    memberships = user.company_memberships.all()

    company = get_object_or_404(
        Company.objects.filter(
            pk__in=memberships.values_list(
                "company_id",
                flat=True,
            )
        ),
        pk=company_id,
    )

    # --------------------------------------------------
    # FORM VALIDATION
    # --------------------------------------------------

    form = CompanyForm(
        request.POST,
        instance=company,
        user=request.user,
    )

    if not form.is_valid():
        return htmx_error(
            request,
            {
                field: [str(error) for error in errors]
                for field, errors in form.errors.items()
            },
        )

    # --------------------------------------------------
    # UPDATE
    # --------------------------------------------------

    try:
        with transaction.atomic():

            company = form.save()

        logger.info(
            "Company updated successfully: company_id=%s user_id=%s",
            company.id,
            request.user.id,
        )



        return htmx_success(
            request,
            "Company successfully updated.",
            redirect_url=reverse("core:company_details", args=[company_id]),
            target="#settings-display"
        )

    except ValidationError as e:

        errors = (
            e.message_dict
            if hasattr(e, "message_dict")
            else {"__all__": e.messages}
        )

        return htmx_error(
            request,
            errors,
        )

    except Exception:

        logger.exception(
            "Unexpected error while updating company: "
            "company_id=%s user_id=%s",
            company_id,
            request.user.id,
        )

        return htmx_error(
            request,
            "Failed to update company due to an internal server error.",
        )
