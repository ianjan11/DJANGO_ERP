import logging
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from accounting.models import PaymentTerm
from core.utils import htmx_error, htmx_success
from core.utils.format_errors import _format_form_errors
from core.utils.module import _render
from inventory.models import Warehouse
from core.utils.company_roles import has_company_permission

from users.forms.profile_and_membership_form import (
    UserProfileForm,
    CompanyMembershipForm,
)
from users.forms.register_form import UserSignUpForm
from users.models import CompanyMembership, UserProfile


logger = logging.getLogger("users.company_membership")

MODULE = "settings"


# ============================================================
# PERMISSION HELPERS
# ============================================================

def _require_company(request):

    company = getattr(request, "company", None)

    if not company:
        raise PermissionDenied(
            "Action restricted: No active tenant company found."
        )

    return company


def _require_user_permission(request, permission):

    company = _require_company(request)

    if not has_company_permission(
        request.user,
        company,
        permission,
    ):
        raise PermissionDenied(
            "You do not have permission to perform this action."
        )

    return company


def _user_permissions(request):

    company = _require_company(request)

    permission_map = {
        "can_view_users": "users.view_user",
        "can_create_user": "users.add_user",
        "can_edit_user": "users.change_user",
        "can_manage_company_members": "users.can_manage_company_members",
        "can_assign_company_roles": "users.can_assign_company_roles",
        "can_deactivate_company_members": (
            "users.can_deactivate_company_members"
        ),
    }

    return {
        key: has_company_permission(
            request.user,
            company,
            permission,
        )
        for key, permission in permission_map.items()
    }


def _membership_queryset(company):

    return (
        CompanyMembership.objects
        .filter(company=company)
        .select_related("user", "company")
    )


def _restrict_role_assignment(form, request):

    """
    Prevent users without role-assignment permission from
    changing company roles through the membership form.

    Disabled Django form fields retain their existing values
    when the form is saved.
    """

    can_assign_roles = has_company_permission(
        request.user,
        request.company,
        "users.can_assign_company_roles",
    )

    if can_assign_roles:
        return

    role_fields = (
        "role",
        "roles",
        "company_role",
        "company_roles",
    )

    for field_name in role_fields:

        if field_name in form.fields:
            form.fields[field_name].disabled = True


# ============================================================
# COMPANY MEMBERS LIST
# ============================================================

@login_required
@require_GET
def tenants_list_view(request):

    # --------------------------------------------------
    # VIEW PERMISSION
    # --------------------------------------------------

    company = _require_user_permission(
        request,
        "users.view_user",
    )

    # --------------------------------------------------
    # COMPANY-SCOPED MEMBERS
    # --------------------------------------------------

    members = (
        _membership_queryset(company)
        .filter(is_active=True)
        .order_by("user__email", "pk")
    )

    # --------------------------------------------------
    # SEARCH
    # --------------------------------------------------

    search_member = request.GET.get(
        "search_member",
        "",
    ).strip()

    if search_member:

        members = members.filter(
            Q(user__first_name__icontains=search_member)
            | Q(user__last_name__icontains=search_member)
            | Q(user__email__icontains=search_member)
        )

    # --------------------------------------------------
    # PAGINATION
    # --------------------------------------------------

    page_obj = Paginator(
        members,
        10,
    ).get_page(
        request.GET.get("page")
    )

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    context = {
        "members": page_obj,
        "permissions": _user_permissions(request),
    }

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    template = (
        "core/settings/tenants/partials/tenants_list_partial.html"
        if request.headers.get("HX-Request")
        else "core/settings/tenants/tenants_list.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


# ============================================================
# EMPTY TENANT FORM
# ============================================================

@login_required
@require_GET
def get_tenant_form(request):

    # --------------------------------------------------
    # CREATE PERMISSION
    # --------------------------------------------------

    _require_user_permission(
        request,
        "users.add_user",
    )

    # --------------------------------------------------
    # FORM
    # --------------------------------------------------

    form = UserSignUpForm()

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    context = {
        "form": form,
        "form_context": "settings",
        "back_url": reverse("core:tenant_user_list"),
        "back_label": "Staff Members",
        "permissions": _user_permissions(request),
    }

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    template = (
        "core/settings/tenants/partials/tenant_form_partial.html"
        if request.headers.get("HX-Request")
        else "core/settings/tenants/tenant_form.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


# ============================================================
# TENANT DETAILS
# ============================================================

@login_required
@require_GET
def tenant_details(request, membership_id):

    # --------------------------------------------------
    # VIEW PERMISSION
    # --------------------------------------------------

    company = _require_user_permission(
        request,
        "users.view_user",
    )

    # --------------------------------------------------
    # COMPANY-SCOPED MEMBERSHIP
    # --------------------------------------------------

    membership = get_object_or_404(
        _membership_queryset(company),
        pk=membership_id,
    )

    # --------------------------------------------------
    # USER PROFILE
    # --------------------------------------------------

    profile = UserProfile.objects.filter(
        user=membership.user,
    ).first()

    # --------------------------------------------------
    # FORMS
    # --------------------------------------------------

    profile_form = UserProfileForm(
        instance=profile,
        company=company,
    )

    membership_form = CompanyMembershipForm(
        instance=membership,
        user=membership.user,
        company=request.company
    )

    _restrict_role_assignment(
        membership_form,
        request,
    )

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    context = {
        "membership": membership,
        "tenant": profile,
        "profile_form": profile_form,
        "membership_form": membership_form,
        "form_context": "settings",
        "back_url": reverse("core:tenant_user_list"),
        "back_label": "Staff Members",
        "target": "#settings-display",
        "permissions": _user_permissions(request),
    }

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    template = (
        "core/settings/tenants/partials/tenant_detail_partial.html"
        if request.headers.get("HX-Request")
        else "core/settings/tenants/tenant_detail.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


# ============================================================
# CREATE TENANT USER
# ============================================================

@login_required
@require_POST
def tenant_create_view(request):

    # --------------------------------------------------
    # CREATE PERMISSION
    # --------------------------------------------------

    company = _require_user_permission(
        request,
        "users.add_user",
    )

    # --------------------------------------------------
    # FORM VALIDATION
    # --------------------------------------------------

    form = UserSignUpForm(request.POST)

    if not form.is_valid():

        return htmx_error(
            request,
            _format_form_errors(form),
        )

    # --------------------------------------------------
    # CREATE USER, PROFILE AND MEMBERSHIP
    # --------------------------------------------------

    try:

        with transaction.atomic():

            user = form.save()

            default_warehouse = Warehouse.objects.filter(
                company=company,
                active=True,
            ).first()

            default_payment_term = PaymentTerm.objects.filter(
                company=company,
            ).first()

            UserProfile.objects.create(
                user=user,
                default_location=default_warehouse,
                default_currency=company.currency,
                default_payment_term=default_payment_term,
            )

            membership = CompanyMembership.objects.create(
                company=company,
                user=user,
                is_active=True,
            )

        logger.info(
            "Company member created successfully: "
            "user_id=%s membership_id=%s company_id=%s created_by=%s",
            user.id,
            membership.id,
            company.id,
            request.user.id,
        )

    except IntegrityError:

        logger.exception(
            "Database integrity error while creating company member: "
            "company_id=%s created_by=%s",
            company.id,
            request.user.id,
        )

        return htmx_error(
            request,
            "This user or company membership already exists.",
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
            "Unexpected error while creating company member: "
            "company_id=%s created_by=%s",
            company.id,
            request.user.id,
        )

        return htmx_error(
            request,
            "Failed to create user due to an internal server error.",
        )

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    messages.success(
        request,
        "User created successfully.",
    )

    return htmx_success(
        request,
        message="User created successfully.",
    )


# ============================================================
# UPDATE USER PROFILE AND MEMBERSHIP
# ============================================================

@login_required
@require_POST
def user_profile_update(request, membership_id):

    # --------------------------------------------------
    # EDIT PERMISSION
    # --------------------------------------------------

    company = _require_user_permission(
        request,
        "users.change_user",
    )

    # --------------------------------------------------
    # MEMBERSHIP MANAGEMENT PERMISSION
    # --------------------------------------------------

    _require_user_permission(
        request,
        "users.can_manage_company_members",
    )

    # --------------------------------------------------
    # COMPANY-SCOPED MEMBERSHIP
    # --------------------------------------------------

    membership = get_object_or_404(
        _membership_queryset(company),
        pk=membership_id,
    )

    # --------------------------------------------------
    # USER PROFILE
    # --------------------------------------------------

    profile, _ = UserProfile.objects.get_or_create(
        user=membership.user,
    )

    # --------------------------------------------------
    # FORMS
    # --------------------------------------------------

    profile_form = UserProfileForm(
        request.POST,
        instance=profile,
        company=company,
    )

    membership_form = CompanyMembershipForm(
        request.POST,
        instance=membership,
        user=membership.user,
        company=request.company
    )

    _restrict_role_assignment(
        membership_form,
        request,
    )

    # --------------------------------------------------
    # VALIDATION
    # --------------------------------------------------

    profile_valid = profile_form.is_valid()
    membership_valid = membership_form.is_valid()

    if not profile_valid or not membership_valid:

        errors = {}

        if not profile_valid:
            errors.update(
                _format_form_errors(profile_form)
            )

        if not membership_valid:
            errors.update(
                _format_form_errors(membership_form)
            )

        return htmx_error(
            request,
            errors,
        )

    # --------------------------------------------------
    # UPDATE
    # --------------------------------------------------

    try:

        with transaction.atomic():

            profile_form.save()
            membership_form.save()

        logger.info(
            "Company member updated successfully: "
            "membership_id=%s user_id=%s company_id=%s updated_by=%s",
            membership.id,
            membership.user_id,
            company.id,
            request.user.id,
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
            "Unexpected error while updating company member: "
            "membership_id=%s company_id=%s updated_by=%s",
            membership_id,
            company.id,
            request.user.id,
        )

        return htmx_error(
            request,
            "Failed to update user profile and membership "
            "due to an internal server error.",
        )

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    return htmx_success(
        request,
        message="User updated successfully.",
    )
