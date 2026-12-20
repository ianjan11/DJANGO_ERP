
import json
import logging
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
)
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounting.events.accounting_events import create_event
from accounting.events.types import AccountingEventType
from accounting.forms import ReconcilePaymentForm
from accounting.forms.account_move_form import MoveForm, MoveLineFormSet
from accounting.models import AccountMove, AccountMoveLine, PartialReconcile
from accounting.services import create_payload, reverse_move
from accounting.services.account_move_services.account_move_loader import (
    load_account_move,
)
from accounting.services.account_move_services.account_move_state_service import (
    AccountMoveStateService,
)
from accounting.services.account_move_services.finalize_manual_journal import (
    finalize_manual_journal_post,
)
from accounting.services.account_move_services.get_default_journal import (
    get_default_journal,
)
from accounting.utils.get_account_move_source import get_source
from accounting.utils.permissions import (
    _accounting_permissions,
    require_accounting_permission,
)
from core.events import dispatch
from core.services.document_service.core.payload_builder import build_payload
from core.services.document_service.document_service import DocumentService
from core.services.document_service.presentation.htmx_swap_service import (
    UIResponseService,
)
from core.utils import htmx_error, htmx_success


logger = logging.getLogger("accounting.journal")

journal_state = AccountMoveStateService()

CUSTOMER_MOVE_TYPES = ["out_invoice", "out_refund"]
VENDOR_MOVE_TYPES = ["in_invoice", "in_refund"]


def _get_applicable_move_types(move_type: str) -> list[str]:
    """Return matching document move types based on current move orientation."""
    if move_type in CUSTOMER_MOVE_TYPES:
        return CUSTOMER_MOVE_TYPES

    if move_type in VENDOR_MOVE_TYPES:
        return VENDOR_MOVE_TYPES

    return CUSTOMER_MOVE_TYPES + VENDOR_MOVE_TYPES


def _build_context(request, move, header_form, formset):
    lines = list(
        move.lines.select_related("account").exclude(
            line_type=AccountMoveLine.LineType.PRODUCT
        )
    )

    partial_reconcile = PartialReconcile.objects.filter(
        Q(debit_line__in=lines) | Q(credit_line__in=lines)
    ).select_related(
        "debit_line__move",
        "credit_line__move",
        "debit_line__account",
        "credit_line__account",
    )

    form = ReconcilePaymentForm()
    reconciled_moves_data = []

    for rec in partial_reconcile:
        if rec.debit_line in lines:
            target_line = rec.credit_line
        else:
            target_line = rec.debit_line

        reconciled_move = target_line.move

        if reconciled_move == move:
            continue

        reconciled_moves_data.append({
            "partial_reconcile_id": rec.id,
            "move": reconciled_move,
            "reference": reconciled_move.ref or reconciled_move.name,
            "source": get_source(reconciled_move),
            "date": reconciled_move.issue_date,
            "amount_applied": rec.amount,
            "amount_residual": reconciled_move.amount_residual,
            "amount_total": reconciled_move.amount_total,
            "currency": reconciled_move.currency,
        })

    return {
        "form": form,
        "reconciled_invoices": reconciled_moves_data,
        "partner_type": getattr(move.partner, "partner_type", None),
        "move": move,
        "header_form": header_form,
        "formset": formset,
        "lines": lines,
        "partial_reconcile": partial_reconcile,
        "flags": journal_state.get_flags(move),
        "permissions": _accounting_permissions(request),
        "back_url": reverse("accounting:journal_entries"),
        "back_label": "Journal Entries",
        "target": "#accounting-display",
    }


@login_required
def journal_entries(request):
    require_accounting_permission(
        request,
        "accounting.view_accountmove",
    )


    today = timezone.now().date()

    from django.db.models import Count, Q

    qs = (
        AccountMove.objects
        .filter(company=request.company)
        .annotate(
            journal_line_count=Count(
                "lines",
                filter=~Q(lines__line_type=AccountMoveLine.LineType.PRODUCT),
            )
        )
        # NOT (cancelled AND no journal lines) → hides cancelled drafts only
        .exclude(
            state=AccountMove.State.CANCELLED,
            journal_line_count=0,
        )
    )
    invoices_to_exclude = qs.filter(
        move_type__in=(AccountMove.MoveType.OUT_INVOICE,AccountMove.MoveType.IN_INVOICE,
                       AccountMove.MoveType.OUT_REFUND, AccountMove.MoveType.OUT_REFUND),
        state__in= (AccountMove.State.CANCELLED, AccountMove.State.DRAFT, )
    )


    qs = qs.exclude(
        id__in = invoices_to_exclude
    )


    search_move = request.GET.get("search_move")
    if search_move:
        qs = qs.filter(
            Q(ref__icontains=search_move)
            | Q(name__icontains=search_move)
        )

    move_status = request.GET.get("move_status")
    if move_status:
        qs = qs.filter(state=move_status)

    preset = request.GET.get("preset")
    target_date = request.GET.get("target_date")

    if target_date:
        qs = qs.filter(issue_date=target_date)

    elif preset == "Today":
        qs = qs.filter(issue_date=today)

    elif preset == "ThisWeek":
        week_start = today - timedelta(days=today.weekday())
        week_end = week_start + timedelta(days=6)

        qs = qs.filter(
            issue_date__gte=week_start,
            issue_date__lte=week_end,
        )

    elif preset == "ThisMonth":
        qs = qs.filter(
            issue_date__year=today.year,
            issue_date__month=today.month,
        )

    elif preset == "ThisYear":
        qs = qs.filter(issue_date__year=today.year)

    qs = qs.select_related("company").order_by("-created_at")

    paginator = Paginator(qs, 10)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = {
        "page_obj": page_obj,
        "search_move": search_move or "",
        "move_status": move_status or "",
        "preset": preset or "",
        "target_date": target_date or "",
        "permissions": _accounting_permissions(request),
    }

    template = (
        "accounting/journals/partials/journals_table.html"
        if request.headers.get("HX-Request")
        else "accounting/journals/journals_list.html"
    )

    return render(request, template, context)


@login_required
def journal_create_or_detail(request, move_id=None):

    # CREATE FLOW
    if not move_id:
        require_accounting_permission(
            request,
            "accounting.add_accountmove",
        )

        try:
            with transaction.atomic():
                default_journal = get_default_journal(request.company)

                move = AccountMove.objects.create(
                    move_type=AccountMove.MoveType.ENTRY,
                    issue_date=timezone.now().date(),
                    company=request.company,
                    currency=request.company.currency,
                    created_by=request.user,
                    journal=default_journal,
                )

                event = create_event(
                    event_type=AccountingEventType.ACCOUNT_MOVE_CREATED,
                    user_id=request.user.id,
                    source=(
                        "htmx"
                        if request.headers.get("HX-Request")
                        else "web"
                    ),
                    payload={
                        "move": move,
                    },
                )

                transaction.on_commit(lambda: dispatch(event))

        except Exception as e:
            logger.exception("Failed to create account move: %s", e)
            messages.error(
                request,
                "Something went wrong. Please try again.",
            )
            return htmx_error(
                request,
                "Failed to initialize draft document. Please try again.",
            )

        return redirect(
            "accounting:journal_detail",
            move_id=move.id,
        )

    # DETAIL FLOW
    require_accounting_permission(
        request,
        "accounting.view_accountmove",
    )

    move = load_account_move(move_id, request)

    header_form = MoveForm(
        request.POST or None,
        company=request.company,
        instance=move,
    )

    formset = MoveLineFormSet(
        request.POST or None,
        instance=move,
        form_kwargs={"doc": move},
        prefix="items",
    )

    context = _build_context(
        request=request,
        move=move,
        header_form=header_form,
        formset=formset,
    )

    template = (
        "accounting/journals/partials/journal_detail_partial.html"
        if request.headers.get("HX-Request")
        else "accounting/journals/journal_detail.html"
    )

    return render(request, template, context)


@login_required
def journal_item_row(request, move_id):
    require_accounting_permission(
        request,
        "accounting.change_accountmove",
    )

    move = load_account_move(
        move_id,
        request,
        for_update=False,
    )

    result = journal_state.is_editable(move)

    if not result:
        message = "This Journal Entry cannot be edited right now."

        return htmx_error(
            request,
            message,
        )

    partner_id = move.partner_id

    if not partner_id:
        if request.headers.get("HX-Request"):
            response = HttpResponse(status=204)
            response["HX-Trigger"] = json.dumps({
                "showNotification": {
                    "message": "Please select a partner first.",
                    "level": "error",
                }
            })
            return response

        messages.error(
            request,
            "Please select a partner first.",
        )
        return redirect(
            "accounting:journal_detail",
            move_id=move_id,
        )

    prefix = request.GET.get("prefix", "items")
    total_forms = int(request.GET.get("total_forms", 0))

    formset = MoveLineFormSet(
        instance=move,
        prefix=prefix,
        form_kwargs={"doc": move},
    )

    form = formset.empty_form
    form.prefix = f"{prefix}-{total_forms}"

    html = render_to_string(
        "accounting/journals/partials/journal_item_row.html",
        {
            "form": form,
            "move": move,
        },
        request=request,
    )

    return HttpResponse(html)


@login_required
@require_POST
def journal_update(request):
    require_accounting_permission(
        request,
        "accounting.change_accountmove",
    )

    move_id = request.POST.get("move_id")

    if not move_id:
        return HttpResponseBadRequest("Missing move_id")

    with transaction.atomic():
        move = load_account_move(
            move_id,
            request,
            for_update=True,
        )

        result = journal_state.is_editable(move)

        if not result:
            message = "This Journal Entry cannot be edited right now."

            return htmx_error(
                request,
                message,
            )

        payload, dropped_unsaved_rows = build_payload(
            request.POST,
            doc_type="entry",
        )

        try:
            context = DocumentService().apply_state(
                doc_instance=move,
                payload=payload,
                dropped_unsaved_rows=dropped_unsaved_rows,
                request=request,
                user=request.user,
            )

        except Exception:
            logger.exception(
                "apply_state failed for move_id=%s",
                move_id,
            )
            raise

    return UIResponseService().render(
        request=request,
        payload=context,
    )


@login_required
def journal_totals(request, move_id):
    require_accounting_permission(
        request,
        "accounting.view_accountmove",
    )

    move = load_account_move(move_id, request)

    return render(
        request,
        "accounting/journals/partials/journal_totals.html",
        {"move": move},
    )


@require_POST
@login_required
def post_journal_view(request, move_id):
    require_accounting_permission(
        request,
        "accounting.can_post_account_move",
    )

    detail_url = reverse(
        "accounting:journal_detail",
        kwargs={"move_id": move_id},
    )

    try:
        with transaction.atomic():
            move = load_account_move(
                move_id,
                request,
                for_update=True,
            )

            if not move.has_items():
                return htmx_error(
                    request,
                    "Journal has no items.",
                    detail_url,
                )

            state_service = AccountMoveStateService()

            result = state_service.transition(
                move,
                state_service.POSTED,
            )

            if not result.get("success"):
                raise ValidationError(
                    result.get("errors")
                    or "This journal cannot be posted right now."
                )

            finalize_manual_journal_post(
                move,
                request.user,
            )

            event = create_event(
                event_type=AccountingEventType.ACCOUNT_MOVE_POSTED,
                payload={
                    "move_id": move.pk,
                    "name": move.name,
                    "partner_id": move.partner_id,
                    "amount": str(move.amount_total),
                },
                user_id=request.user.pk,
                source=(
                    "htmx"
                    if request.headers.get("HX-Request")
                    else "web"
                ),
            )

            transaction.on_commit(lambda: dispatch(event))

    except ValidationError as e:
        message = (
            " ".join(e.messages)
            if hasattr(e, "messages")
            else str(e)
        )
        return htmx_error(request, message, detail_url)

    except (Http404, PermissionDenied):
        raise

    except Exception:
        logger.exception(
            "Failed to post move %s",
            move_id,
        )
        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Move Posted Successfully",
        redirect_url=detail_url,
        target="#accounting-display",
    )


@require_POST
@login_required
def cancel_journal_view(request, move_id):
    require_accounting_permission(
        request,
        "accounting.can_cancel_account_move",
    )

    detail_url = reverse(
        "accounting:journal_detail",
        kwargs={"move_id": move_id},
    )

    try:
        with transaction.atomic():
            move = load_account_move(
                move_id,
                request,
                for_update=True,
            )

            state_service = AccountMoveStateService()

            # Capture the original state before transition.
            previous_state = move.state

            # Reversing a posted journal is a separate permission.
            if previous_state == state_service.POSTED:
                require_accounting_permission(
                    request,
                    "accounting.can_reverse_account_move",
                )

                if move.reversal_move_id:
                    raise ValidationError(
                        "This journal already has an accounting reversal."
                    )

            result = state_service.transition(
                move,
                state_service.CANCELLED,
            )

            if not result.get("success"):
                errors = result.get("errors")

                if isinstance(errors, dict):
                    error_messages = []

                    for field_errors in errors.values():
                        error_messages.extend(field_errors)

                    raise ValidationError(
                        error_messages
                        or "This move cannot be cancelled right now."
                    )

                raise ValidationError(
                    errors
                    or "This move cannot be cancelled right now."
                )

            reversal_move = None

            if previous_state == state_service.POSTED:
                reversal_payload = create_payload(
                    ref=move.name,
                    reason="cancelled",
                    amount=str(move.amount_total),
                    source="move",
                    origin_id=move.pk,
                    origin_type="move",
                )

                reversal_move = reverse_move(
                    reversal_payload,
                    request.user,
                )

                move.reversal_move = reversal_move

            update_fields = ["state"]

            if reversal_move:
                update_fields.append("reversal_move")

            move.save(update_fields=update_fields)

            event = create_event(
                event_type=AccountingEventType.ACCOUNT_MOVE_CANCELLED,
                payload={
                    "move_id": move.pk,
                    "move_name": move.name,
                    "partner_id": move.partner_id,
                    "previous_status": previous_state,
                    "new_status": state_service.CANCELLED,
                    "account_move_reversed": bool(reversal_move),
                    "reversal_move_id": (
                        reversal_move.pk
                        if reversal_move
                        else None
                    ),
                },
                user_id=request.user.pk,
                source=(
                    "htmx"
                    if request.headers.get("HX-Request")
                    else "web"
                ),
            )

            transaction.on_commit(lambda: dispatch(event))

    except ValidationError as e:
        message = (
            " ".join(e.messages)
            if hasattr(e, "messages")
            else str(e)
        )

        return htmx_error(
            request,
            message,
            detail_url,
        )

    except PermissionDenied:
        return htmx_error(
            request,
            "You do not have permission to cancel or reverse this journal.",
            detail_url,
        )

    except Http404:
        raise

    except Exception:
        logger.exception(
            "Failed to cancel journal %s",
            move_id,
        )

        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Journal cancelled successfully.",
        redirect_url=detail_url,
        target="#accounting-display",
    )


@require_POST
@login_required
def delete_journal_view(request, move_id):
    require_accounting_permission(
        request,
        "accounting.delete_accountmove",
    )

    list_url = reverse("accounting:journal_entries")

    try:
        with transaction.atomic():
            move = load_account_move(
                move_id,
                request,
                for_update=True,
            )

            state_service = AccountMoveStateService()

            if not state_service.can_delete(move):
                raise ValidationError(
                    "This move cannot be deleted right now."
                )

            move_pk = move.pk
            move_name = move.name
            partner_id = move.partner_id

            move.delete()

            event = create_event(
                event_type=AccountingEventType.ACCOUNT_MOVE_DELETED,
                payload={
                    "move_id": move_pk,
                    "move_name": move_name,
                    "partner_id": partner_id,
                },
                user_id=request.user.pk,
                source=(
                    "htmx"
                    if request.headers.get("HX-Request")
                    else "web"
                ),
            )

            transaction.on_commit(lambda: dispatch(event))

    except ValidationError as e:
        message = (
            " ".join(e.messages)
            if hasattr(e, "messages")
            else str(e)
        )

        return htmx_error(
            request,
            message,
            list_url,
        )

    except PermissionDenied:
        return htmx_error(
            request,
            "You do not have permission to delete this journal.",
            list_url,
        )

    except Http404:
        raise

    except Exception:
        logger.exception(
            "Failed to delete journal %s",
            move_id,
        )

        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            list_url,
        )

    return htmx_success(
        request,
        message="Journal deleted successfully.",
        redirect_url=list_url,
        target="#accounting-display",
    )
