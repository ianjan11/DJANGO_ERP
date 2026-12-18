
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounting.forms.default_journal_form import DefaultJournalForm
from accounting.utils.permissions import (
    _accounting_permissions,
    require_accounting_permission,
)
from core.utils import htmx_error, htmx_success
from core.utils.format_errors import _format_form_errors
from core.utils.module import _render


MODULE = "accounting"
logger = logging.getLogger(__name__)


@login_required
def company_default_journals_view(request):

    company = getattr(request, "company", None)

    if not company:
        return htmx_error(
            request,
            "User has no company assigned."
        )

    require_accounting_permission(
        request,
        "accounting.view_journal",
    )

    company_journals = (
        company.journal_settings
        .all()
        .select_related("journal")
    )

    search_journal = request.GET.get(
        "search_journal",
        ""
    ).strip()

    if search_journal:
        company_journals = company_journals.filter(
            Q(journal__name__icontains=search_journal)
            | Q(journal__code__icontains=search_journal)
            | Q(key__icontains=search_journal)
        )

    form = DefaultJournalForm(company=company)

    paginator = Paginator(company_journals, 10)
    page_obj = paginator.get_page(
        request.GET.get("page", 1)
    )

    context = {
        "company_journals": page_obj,
        "back_url": reverse("accounting:journals_list"),
        "back_label": "Journals",
        "form": form,
        "permissions": _accounting_permissions(request),
    }

    template = (
        "accounting/configurations/journals/partials/default_journals_partial.html"
        if request.headers.get("HX-Request")
        else "accounting/configurations/journals/default_journals.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE
    )


@require_POST
@login_required
def edit_default_journals_view(request):

    company = getattr(request, "company", None)

    if not company:
        return htmx_error(
            request,
            "User has no company assigned."
        )

    require_accounting_permission(
        request,
        "accounting.change_journal",
    )

    key_id = request.POST.get("key_id")

    if not key_id:
        return htmx_error(
            request,
            "Invalid default journal setting selected."
        )

    default_journal = company.journal_settings.filter(
        id=key_id
    ).first()

    if not default_journal:
        return htmx_error(
            request,
            "Invalid default journal setting selected."
        )

    form = DefaultJournalForm(
        request.POST,
        instance=default_journal,
        company=company
    )

    if not form.is_valid():
        errors = _format_form_errors(form)

        return htmx_error(
            request,
            errors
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
                "journalValidationError": {
                    "errors": errors
                }
            },
        )

    except Exception:
        logger.exception(
            "Unexpected error occurred during default journal update"
        )

        return htmx_error(
            request,
            "Failed to save journal due to an internal server error.",
            trigger={
                "journalFailed": {
                    "message": (
                        "Failed to update default journal "
                        "due to an internal error."
                    )
                }
            },
        )

    return htmx_success(
        request,
        "Journal updated successfully.",
        trigger={
            "journalSuccess": {
                "message": "Default Journal updated successfully."
            }
        },
    )
