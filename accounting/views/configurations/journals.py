
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounting.forms.journal_form import JournalForm
from accounting.models import Journal
from accounting.services.account_move_services.journal_loader import load_Journal
from accounting.utils.permissions import (
    _accounting_permissions,
    require_accounting_permission,
)
from core.utils import htmx_error, htmx_success
from core.utils.module import _render


logger = logging.getLogger("accounting.journals")

MODULE = "accounting"


def _build_context(request, journals):

    paginator = Paginator(journals, 10)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return {
        "journals": page_obj,
        "permissions": _accounting_permissions(request),
    }


@login_required
def journals_list_view(request):

    company = getattr(request, "company", None)

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
        )

    require_accounting_permission(
        request,
        "accounting.view_journal",
    )

    journals = Journal.objects.filter(
        company=company,
    )

    search_journal = request.GET.get(
        "search_journal",
        "",
    ).strip()

    if search_journal:
        journals = journals.filter(
            Q(name__icontains=search_journal)
            | Q(code__icontains=search_journal)
            | Q(type__icontains=search_journal)
        )

    journals = journals.order_by("code")

    context = _build_context(
        request,
        journals,
    )

    template = (
        "accounting/configurations/journals/partials/journals_list_partial.html"
        if request.headers.get("HX-Request")
        else "accounting/configurations/journals/journals_list.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
def journal_detail(request, journal_id):

    company = getattr(request, "company", None)

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
        )

    require_accounting_permission(
        request,
        "accounting.view_journal",
    )

    journal = load_Journal(
        journal_id,
        request,
    )

    form = JournalForm(
        company=company,
        instance=journal,
    )

    context = {
        "journal": journal,
        "form": form,
        "back_url": reverse("accounting:journals_list"),
        "back_label": "Journals",
        "permissions": _accounting_permissions(request),
    }

    template = (
        "accounting/configurations/journals/partials/journal_detail_partial.html"
        if request.headers.get("HX-Request")
        else "accounting/configurations/journals/journal_detail.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
@require_POST
def edit_journal(request, journal_id):

    company = getattr(request, "company", None)

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
            trigger={
                "JournalFailed": {
                    "message": "User has no company assigned."
                }
            },
        )

    require_accounting_permission(
        request,
        "accounting.change_journal",
    )

    try:
        with transaction.atomic():

            journal = load_Journal(
                journal_id,
                request,
                for_update=True,
            )

            form = JournalForm(
                company,
                request.POST,
                instance=journal,
            )

            if not form.is_valid():
                errors = {
                    field: [str(error) for error in error_list]
                    for field, error_list in form.errors.items()
                }

                return htmx_error(
                    request,
                    errors,
                    trigger={
                        "journalValidationError": {
                            "errors": errors
                        }
                    },
                )

            form.save()

    except ValidationError as exc:
        errors = (
            exc.message_dict
            if hasattr(exc, "message_dict")
            else {"__all__": exc.messages}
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
            "Unexpected error occurred during journal update."
        )

        return htmx_error(
            request,
            "Failed to save journal due to an internal server error.",
            trigger={
                "journalFailed": {
                    "message": (
                        "Failed to save journal due to an internal error."
                    )
                }
            },
        )

    return htmx_success(
        request,
        "Journal updated successfully.",
        trigger={
            "JournalSuccess": {
                "message": "Journal updated successfully."
            }
        },
    )


@login_required
def get_empty_journal_form(request):

    company = getattr(request, "company", None)

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
        )

    require_accounting_permission(
        request,
        "accounting.add_journal",
    )

    form = JournalForm(
        company=company,
    )

    context = {
        "form": form,
        "journal": None,
        "back_url": reverse("accounting:journals_list"),
        "back_label": "Journals",
        "permissions": _accounting_permissions(request),
    }

    template = (
        "accounting/configurations/journals/partials/journal_form_partial.html"
        if request.headers.get("HX-Request")
        else "accounting/configurations/journals/journal_form.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
@require_POST
def create_journal(request):

    company = getattr(request, "company", None)

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
        )

    require_accounting_permission(
        request,
        "accounting.add_journal",
    )

    form = JournalForm(
        company,
        data=request.POST,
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
            journal = form.save(commit=False)
            journal.company = company
            journal.save()
            form.save_m2m()

    except ValidationError as exc:
        errors = (
            exc.message_dict
            if hasattr(exc, "message_dict")
            else {"__all__": exc.messages}
        )

        return htmx_error(
            request,
            errors,
        )

    except Exception:
        logger.exception(
            "Unexpected error while creating journal."
        )

        return htmx_error(
            request,
            "Failed to create journal due to an internal server error.",
        )

    return htmx_success(
        request,
        "Journal created successfully.",
    )


@login_required
@require_POST
def delete_journal(request):

    company = getattr(request, "company", None)

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
        )

    require_accounting_permission(
        request,
        "accounting.delete_journal",
    )

    journal_ids = request.POST.getlist("journal_ids")

    if not journal_ids:
        return htmx_error(
            request,
            "No journals were selected for deletion.",
        )

    try:
        with transaction.atomic():

            journals_qs = Journal.objects.filter(
                id__in=journal_ids,
                company=company,
            ).select_for_update()

            count = journals_qs.count()

            if count == 0:
                return htmx_error(
                    request,
                    "Selected journals were not found or access denied.",
                )

            # Keep instance deletion to preserve model hooks and signals.
            for journal in journals_qs:
                journal.delete()

    except ValidationError as exc:
        errors = (
            exc.message_dict
            if hasattr(exc, "message_dict")
            else {"__all__": exc.messages}
        )

        return htmx_error(
            request,
            errors,
        )

    except Exception:
        logger.exception(
            "Unexpected error occurred during journal deletion."
        )

        return htmx_error(
            request,
            "Failed to delete journal(s) due to an internal server error.",
        )

    return htmx_success(
        request,
        "Journal deleted successfully.",
        trigger={
            "JournalSuccess": {
                "message": "Journal deleted successfully."
            }
        },
    )
