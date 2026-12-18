
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounting.forms.default_account_form import DefaultAccountForm
from accounting.utils.permissions import (
    _accounting_permissions,
    require_accounting_permission,
)
from core.utils import htmx_error, htmx_success
from core.utils.format_errors import _format_form_errors
from core.utils.module import _render


MODULE = "accounting"
logger = logging.getLogger("accounting.default_accounts")


@login_required
def company_default_accounts_view(request):
    require_accounting_permission(
        request,
        "accounting.view_account",
    )

    company = getattr(request, "company", None)

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
        )

    company_accounts = (
        company.account_settings
        .all()
        .select_related("account")
        .order_by("key")
    )

    search_account = request.GET.get(
        "search_account",
        "",
    ).strip()

    if search_account:
        company_accounts = company_accounts.filter(
            Q(account__name__icontains=search_account)
            | Q(account__code__icontains=search_account)
            | Q(key__icontains=search_account)
        )

    form = DefaultAccountForm(
        company=company,
    )

    paginator = Paginator(
        company_accounts,
        10,
    )

    page_obj = paginator.get_page(
        request.GET.get("page", 1),
    )

    context = {
        "company_accounts": page_obj,
        "form": form,
        "permissions": _accounting_permissions(request),
        "back_url": reverse("accounting:accounts_list"),
        "back_label": "Accounts",
    }

    template = (
        "accounting/configurations/accounts/partials/default_accounts_partial.html"
        if request.headers.get("HX-Request")
        else "accounting/configurations/accounts/default_accounts.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
@require_POST
def edit_default_accounts_view(request):
    require_accounting_permission(
        request,
        "accounting.change_account",
    )

    company = getattr(request, "company", None)

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
        )

    key_id = request.POST.get("key_id")

    if not key_id:
        return htmx_error(
            request,
            "No default account setting was selected.",
        )

    default_account = (
        company.account_settings
        .filter(id=key_id)
        .first()
    )

    if not default_account:
        return htmx_error(
            request,
            "Invalid default account setting selected.",
        )

    form = DefaultAccountForm(
        request.POST,
        instance=default_account,
        company=company,
    )

    if not form.is_valid():
        errors = _format_form_errors(form)

        return htmx_error(
            request,
            errors,
        )

    try:
        with transaction.atomic():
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
            "Unexpected error occurred during default account update"
        )

        return htmx_error(
            request,
            "Failed to save default account due to an internal server error.",
            trigger={
                "accountFailed": {
                    "message": (
                        "Failed to update default account "
                        "due to an internal error."
                    ),
                }
            },
        )

    return htmx_success(
        request,
        "Default account updated successfully.",
        trigger={
            "accountSuccess": {
                "message": "Default account updated successfully.",
            }
        },
    )
