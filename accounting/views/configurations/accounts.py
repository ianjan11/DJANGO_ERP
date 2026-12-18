import logging
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_POST
from accounting.forms.account_form import AccountForm
from accounting.models import Account
from accounting.services.configuration_services.accounts_loader import (
    load_accounts,
)
from accounting.utils.permissions import (
    _accounting_permissions,
    require_accounting_permission,
)
from core.utils import htmx_error, htmx_success
from core.utils.format_errors import _format_form_errors
from core.utils.module import _render


logger = logging.getLogger("accounting.accounts")

MODULE = "accounting"

def _build_context(request, accounts):
    paginator = Paginator(accounts, 10)

    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return {
        "accounts": page_obj,
        "permissions": _accounting_permissions(request),
    }


@login_required
def accounts_list_view(request):
    require_accounting_permission(
        request,
        "accounting.view_account",
    )

    accounts = Account.objects.filter(
        company=request.company,
    )

    search_account = request.GET.get("search_account")
    allow_reconciliation = request.GET.get("allow_reconciliation")

    if search_account:
        accounts = accounts.filter(
            Q(name__icontains=search_account)
            | Q(description__icontains=search_account)
            | Q(code__icontains=search_account)
            | Q(account_type__name__icontains=search_account)
            | Q(internal_type__icontains=search_account)
        )

    if allow_reconciliation in ("true", "on"):
        accounts = accounts.filter(
            allow_reconciliation=True,
        )

    accounts = accounts.order_by("code")

    context = _build_context(
        request,
        accounts,
    )

    template = (
        "accounting/configurations/accounts/partials/accounts_list_partial.html"
        if request.headers.get("HX-Request")
        else "accounting/configurations/accounts/accounts_list.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
def account_detail(request, account_id):
    require_accounting_permission(
        request,
        "accounting.view_account",
    )

    account = load_accounts(
        account_id,
        request,
    )

    form = AccountForm(
        company=request.company,
        instance=account,
    )

    context = {
        "account": account,
        "account_form": form,
        "permissions": _accounting_permissions(request),
        "back_url": reverse("accounting:accounts_list"),
        "back_label": "Accounts",
    }

    template = (
        "accounting/configurations/accounts/partials/account_detail_partial.html"
        if request.headers.get("HX-Request")
        else "accounting/configurations/accounts/account_detail.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
@require_POST
def edit_account(request, account_id):
    require_accounting_permission(
        request,
        "accounting.change_account",
    )

    company = getattr(request, "company", None)

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
            trigger={
                "AccountFailed": {
                    "message": "User has no company assigned.",
                }
            },
        )

    try:
        with transaction.atomic():
            account = load_accounts(
                account_id,
                request,
                for_update=True,
            )

            form = AccountForm(
                request.POST,
                instance=account,
                company=company,
            )

            if not form.is_valid():
                errors = _format_form_errors(form)

                return htmx_error(
                    request,
                    errors,
                    trigger={
                        "accountValidationError": {
                            "errors": errors,
                        }
                    },
                )

            form.save()

    except ValidationError as e:
        errors = (
            e.message_dict
            if hasattr(e, "message_dict")
            else {"__all__": e.messages}
        )

        return htmx_error(
            request,
            errors,
            trigger={
                "accountValidationError": {
                    "errors": errors,
                }
            },
        )

    except Exception:
        logger.exception(
            "Unexpected error occurred during account update"
        )

        return htmx_error(
            request,
            "Failed to save account due to an internal server error.",
            trigger={
                "AccountFailed": {
                    "message": "Failed to save account due to an internal error.",
                }
            },
        )

    return htmx_success(
        request,
        "Account updated successfully.",
        trigger={
            "accountSuccess": {
                "message": "Account updated successfully.",
            }
        },
    )


@login_required
def get_empty_account_form(request):
    require_accounting_permission(
        request,
        "accounting.add_account",
    )

    form = AccountForm(
        company=request.company,
    )

    context = {
        "account_form": form,
        "account": None,
        "permissions": _accounting_permissions(request),
        "back_url": reverse("accounting:accounts_list"),
        "back_label": "Accounts",
    }

    template = (
        "accounting/configurations/accounts/partials/accounts_form_partial.html"
        if request.headers.get("HX-Request")
        else "accounting/configurations/accounts/accounts_form.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
@require_POST
def create_account(request):
    require_accounting_permission(
        request,
        "accounting.add_account",
    )

    company = request.company

    form = AccountForm(
        data=request.POST,
        company=company,
    )

    if not form.is_valid():
        errors = {
            field: [str(error) for error in error_list]
            for field, error_list in form.errors.items()
        }

        return htmx_error(
            request,
            errors,
        )

    try:
        with transaction.atomic():
            account = form.save(commit=False)
            account.company = company
            account.save()
            form.save_m2m()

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
            "Unexpected error while creating account"
        )

        return htmx_error(
            request,
            "Failed to create account due to an internal server error.",
        )

    accounts = Account.objects.filter(
        company=request.company,
    ).order_by("code")

    context = _build_context(
        request,
        accounts,
    )

    template = (
        "accounting/configurations/accounts/partials/accounts_list_partial.html"
        if request.headers.get("HX-Request")
        else "accounting/configurations/accounts/accounts_list.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
@require_POST
def delete_account(request):
    require_accounting_permission(
        request,
        "accounting.delete_account",
    )

    account_ids = request.POST.getlist("account_ids")

    if not account_ids:
        return htmx_error(
            request,
            "No accounts were selected for deletion.",
        )

    try:
        with transaction.atomic():
            accounts_qs = Account.objects.filter(
                id__in=account_ids,
                company=request.company,
            ).select_for_update()

            count = accounts_qs.count()

            if count == 0:
                return htmx_error(
                    request,
                    "Selected accounts were not found or access denied.",
                )

            # Keep instance deletion to preserve model delete hooks/signals.
            for account in accounts_qs:
                account.delete()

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
            "Unexpected error occurred during account deletion"
        )

        return htmx_error(
            request,
            "Failed to delete account(s) due to an internal server error.",
        )

    accounts = Account.objects.filter(
        company=request.company,
    ).order_by("code")

    context = _build_context(
        request,
        accounts,
    )

    template = (
        "accounting/configurations/accounts/partials/accounts_list_partial.html"
        if request.headers.get("HX-Request")
        else "accounting/configurations/accounts/accounts_list.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
@require_POST
def toggle_account_view(request, account_id):
    require_accounting_permission(
        request,
        "accounting.change_account",
    )

    try:
        with transaction.atomic():
            account = load_accounts(
                account_id,
                request=request,
                for_update=True,
            )

            account.is_active = not account.is_active

            account.save(
                update_fields=["is_active"],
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
            trigger={
                "AccountValidationError": {
                    "errors": errors,
                }
            },
        )

    except Exception:
        logger.exception(
            "Unexpected error while toggling account status"
        )

        return htmx_error(
            request,
            "Failed to update account status due to an internal server error.",
        )

    return htmx_success(
        request,
        "Account status updated.",
        trigger={
            "AccountUpdated": {
                "message": "Account status updated successfully.",
            }
        },
    )


@login_required
@require_POST
def toggle_account_reconciliation_view(request, account_id):
    require_accounting_permission(
        request,
        "accounting.change_account",
    )

    try:
        with transaction.atomic():
            account = load_accounts(
                account_id,
                request=request,
                for_update=True,
            )

            account.allow_reconciliation = (
                not account.allow_reconciliation
            )

            account.save(
                update_fields=["allow_reconciliation"],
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
            trigger={
                "AccountValidationError": {
                    "errors": errors,
                }
            },
        )

    except Exception:
        logger.exception(
            "Unexpected error while toggling account reconciliation status"
        )

        return htmx_error(
            request,
            "Failed to update account reconciliation status due to an internal server error.",
        )

    return htmx_success(
        request,
        "Account reconciliation status updated.",
        trigger={
            "AccountUpdated": {
                "message": "Account status updated successfully.",
            }
        },
    )
