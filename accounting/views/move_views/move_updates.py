import logging
from time import process_time_ns

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError, PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Sum
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_POST
from django.shortcuts import render, redirect
from django.http import HttpResponse, HttpResponseBadRequest, Http404

from accounting.events.accounting_events import create_event
from accounting.events.types import AccountingEventType
from accounting.forms import PaymentForm, MoveForm, MoveLineFormSet
from accounting.models import Payment, AccountMove, AccountMoveLine
from accounting.services import reverse_move, create_payload
from accounting.services.account_move_services.account_move_loader import (
    load_account_move,
)
from accounting.services.account_move_services.reverse_service import (
    reverse_qty_invoiced,
)
from accounting.services.invoice.invoice_post import (
    post_invoice,
    post_refund_invoices,
)
from accounting.services.invoice.invoice_state_service import InvoiceStateService
from accounting.services.invoice.creator import create_invoice

from accounting.utils.permissions import (
    require_accounting_permission,
    _accounting_permissions,
)

from core.events import dispatch
from core.services.document_service.document_service import DocumentService
from core.services.document_service.presentation.htmx_swap_service import (
    UIResponseService,
)
from core.services.document_service.core.payload_builder import build_payload
from core.services.tax_engine import TaxCalculatorService
from core.utils import htmx_error, htmx_success

from inventory.models import StockQuant, StockLocation, StockPicking
logger = logging.getLogger("accounting.invoice")
INVOICE_TYPE_REDIRECTS = {
    AccountMove.MoveType.OUT_INVOICE: (
        "accounting:customer_invoices",
        "Customer Invoices",
    ),
    AccountMove.MoveType.OUT_REFUND: (
        "accounting:customers_credit_notes",
        "Customer Credit Notes",
    ),
    AccountMove.MoveType.IN_INVOICE: (
        "accounting:vendor_invoices",
        "Vendor Bills",
    ),
    AccountMove.MoveType.IN_REFUND: (
        "accounting:vendors_credit_notes",
        "Vendor Credit Notes",
    ),
}

CREDIT_TYPE_MAP = {
    "out_invoice": "out_refund",
    "out_refund": "out_invoice",
    "in_invoice": "in_refund",
    "in_refund": "in_invoice",
}

state_service = InvoiceStateService()
PRODUCT = AccountMoveLine.LineType.PRODUCT
PAGE_SIZE = 10


def _get_outstanding(invoice, partner_type, company):
    empty = AccountMove.objects.none()

    if (
        not invoice
        or not invoice.pk
        or not invoice.partner_id
        or not company
        or partner_type not in ("customer", "supplier")
    ):
        return empty, empty

    base = (
        AccountMove.objects
        .filter(
            partner_id=invoice.partner_id,
            company=company,
            state=AccountMove.State.POSTED,
            amount_residual__gt=0,
        )
        .exclude(pk=invoice.pk)
        .select_related("partner")
    )

    # Prepayments: list the SWAP move whose credit sits on AR/AP.
    prepayment_ids = Payment.objects.filter(
        company=company,
        partner_id=invoice.partner_id,
        is_prepayment=True,
        payment_type=(
            "INCOMING" if partner_type == "customer" else "OUTGOING"
        ),
    ).values("pk")

    payments = base.filter(
        is_prepayment_swap=True,
        origin_type="payment",
        origin_id__in=prepayment_ids,
    ).order_by("issue_date", "pk")

    counterpart = CREDIT_TYPE_MAP.get(invoice.move_type)

    credits = (
        base.filter(
            move_type=counterpart,
            is_prepayment_swap=False,
        ).order_by("-issue_date", "-pk")
        if counterpart
        else empty
    )

    return payments, credits


def _build_context(request, invoice, header_form, formset):
    Line = AccountMoveLine
    invoice_id = invoice.pk if invoice else None
    invoice_type = getattr(invoice, "move_type", None)
    company = invoice.company if invoice else getattr(request, "company", None)

    # ------------------------------------------------------------------
    # 1. Stock quants for the fulfillment location
    # ------------------------------------------------------------------
    quants = StockQuant.objects.none()
    location = getattr(invoice, "fulfillment_location", None)
    if location and location.view_location:
        location_ids = StockLocation.objects.filter(
            parent_path__startswith=location.view_location.parent_path
        ).values_list("id", flat=True)
        quants = (
            StockQuant.objects
            .filter(location_id__in=location_ids)
            .select_related("product", "location")
        )

    # ------------------------------------------------------------------
    # 2. Product lines and journal lines
    # ------------------------------------------------------------------
    if invoice:
        product_qs = (
            invoice.lines
            .filter(line_type=Line.LineType.PRODUCT)
            .select_related("product")
            .prefetch_related("taxes")
            .order_by("id")
        )
        journal_qs = (
            invoice.lines
            .exclude(line_type=Line.LineType.PRODUCT)
            .select_related("account")
            .order_by("id")
        )
    else:
        product_qs = journal_qs = Line.objects.none()

    items_page = Paginator(product_qs, PAGE_SIZE).get_page(request.GET.get("page"))
    journal_page = Paginator(journal_qs, PAGE_SIZE).get_page(request.GET.get("journal_page"))

    # Totals come from the full querysets, not the current page.
    journal_totals = journal_qs.aggregate(debit=Sum("debit"), credit=Sum("credit"))
    totals = TaxCalculatorService.calculate_document_taxes(list(product_qs))

    # ------------------------------------------------------------------
    # 3. Credit notes vs. cancellation reversals
    # ------------------------------------------------------------------
    if invoice_id:
        linked = (
            AccountMove.objects
            .filter(origin_type= "account_move", origin_id=invoice_id)
            .select_related("partner")
            .order_by("-issue_date", "-pk")
        )
        # Credit notes: origin only, never reversal_of.
        credit_notes = linked.filter(reversal_of__isnull=True)
        # Cancellation reversals: carry both origin and reversal_of.
        cancellation_reversals = linked.filter(reversal_of__isnull=False)
    else:
        credit_notes = cancellation_reversals = AccountMove.objects.none()

    # ------------------------------------------------------------------
    # 4. Partner type and outstanding payments/credits
    # ------------------------------------------------------------------
    if invoice_type in ("out_invoice", "out_refund"):
        partner_type = "customer"
    elif invoice_type in ("in_invoice", "in_refund"):
        partner_type = "supplier"
    else:
        partner_type = ""

    if invoice:
        outstanding_payments, outstanding_credits = _get_outstanding(
            invoice, partner_type, company,
        )
    else:
        outstanding_payments = outstanding_credits = []

    # ------------------------------------------------------------------
    # 5. Navigation
    # ------------------------------------------------------------------
    back_url, back_label = INVOICE_TYPE_REDIRECTS.get(
        invoice_type,
    )

    return {
        "invoice": invoice,
        "is_new": invoice_id is None,
        "header_form": header_form,
        "formset": formset,
        "totals": totals,

        "quant": quants,
        "items": items_page,
        "credit_lines": product_qs,
        "journal_lines": journal_page,
        "journal_totals": journal_totals,

        "credit_notes": credit_notes,
        "cancellation_reversals": cancellation_reversals,

        "partner_type": partner_type,
        "outstanding_payments": outstanding_payments,
        "outstanding_credits": outstanding_credits,

        "payment_form": PaymentForm(user=request.user, company=request.company),
        "flags": state_service.get_flags(invoice),

        "back_url": reverse(back_url),
        "back_label": back_label,
        "target": "#accounting-display",

        # Template permissions: visibility only.
        "accounting_permissions": _accounting_permissions(request),
    }
# --------------------------------------------------
# CREATE / DETAIL
# --------------------------------------------------
@login_required
def invoice_create_or_detail(request, invoice_id=None):

    # CREATE FLOW
    if not invoice_id:

        require_accounting_permission(
            request,
            "accounting.add_accountmove",
        )

        invoice_type = request.GET.get("invoice_type")

        fallback = INVOICE_TYPE_REDIRECTS.get(invoice_type)

        if not invoice_type or not fallback:
            messages.error(request, "Invalid or missing invoice type.")
            return redirect("accounting:customer_invoices")

        try:
            with transaction.atomic():

                invoice = create_invoice(
                    request,
                    invoice_type=invoice_type,
                )

                event = create_event(
                    event_type=AccountingEventType.INVOICE_CREATED,
                    user_id=request.user.id,
                    source=(
                        "htmx"
                        if request.headers.get("HX-Request")
                        else "web"
                    ),
                    payload={"invoice_id": invoice.id},
                )

                transaction.on_commit(lambda: dispatch(event))

        except Exception:
            logger.exception(
                "Failed to create invoice of type '%s'",
                invoice_type,
            )

            messages.error(
                request,
                "Failed to initialize draft document. Please try again.",
            )

            return htmx_error(
                request,
                "Failed to initialize draft document. Please try again.",
            )

        return redirect(
            "accounting:invoice_create_or_detail",
            invoice_id=invoice.id,
        )

    # DETAIL FLOW
    require_accounting_permission(
        request,
        "accounting.view_accountmove",
    )

    invoice = load_account_move(invoice_id, request)
    move = invoice

    header_form = MoveForm(
        request.POST or None,
        company=request.company,
        instance=move,
    )

    formset = MoveLineFormSet(
        request.POST or None,
        instance=move,
        form_kwargs={"doc": invoice},
        prefix="items",
        queryset=AccountMoveLine.objects.filter(line_type=AccountMoveLine.LineType.PRODUCT),
    )

    context = _build_context(
        request=request,
        invoice=invoice,
        header_form=header_form,
        formset=formset,
    )

    if request.headers.get("HX-Request"):
        return render(
            request,
            "accounting/move_templates/partials/move_detail_partial.html",
            context,
        )

    return render(
        request,
        "accounting/move_templates/move_detail.html",
        context,
    )

# --------------------------------------------------
# ADD INVOICE ITEM ROW
# --------------------------------------------------
@login_required
def invoice_item_row(request, invoice_id):

    require_accounting_permission(
        request,
        "accounting.change_accountmove",
    )

    invoice = load_account_move(invoice_id, request)

    result = state_service.is_editable(invoice)

    if not result:
        message = "This Invoice cannot be edited right now."

        return  htmx_error(
            request,
            message,
        )


    partner_id = invoice.partner_id

    if not partner_id:
        return htmx_error(
            request,
            "Please Select Partner first and try again.",
        )

    prefix = request.GET.get("prefix", "items")
    total_forms = int(request.GET.get("total_forms", 0))

    formset = MoveLineFormSet(
        instance=invoice,
        prefix=prefix,
        form_kwargs={"doc": invoice},
        queryset=AccountMoveLine.objects.filter(line_type=AccountMoveLine.LineType.PRODUCT),

    )

    form = formset.empty_form
    form.prefix = f"{prefix}-{total_forms}"

    html = render_to_string(
        "accounting/move_templates/partials/move_item_row.html",
        {
            "form": form,
            "invoice": invoice,
        },
        request=request,
    )

    return HttpResponse(html)

# --------------------------------------------------
# UPDATE INVOICE
# --------------------------------------------------
@require_POST
@login_required
def invoice_update(request):

    require_accounting_permission(
        request,
        "accounting.change_accountmove",
    )

    invoice_id = request.POST.get("invoice_id")

    if not invoice_id:
        return HttpResponseBadRequest("Missing invoice_id")

    with transaction.atomic():

        invoice = load_account_move(
            invoice_id,
            request,
            for_update=True,
        )

        result = state_service.is_editable(invoice)

        if not result:
            message = "This Invoice cannot be edited right now."

            return htmx_error(
                request,
                message,
            )

        if invoice.move_type in ["out_invoice", "out_refund"]:

            try:
                payload, dropped_unsaved_rows = build_payload(
                    request.POST,
                    doc_type="sales_invoice",
                )

            except ValidationError as e:
                return htmx_error(
                    message=e.message,
                    request=request,
                )

        else:
            payload, dropped_unsaved_rows = build_payload(
                request.POST,
                doc_type="supplier_invoice",
            )

        try:
            context = DocumentService().apply_state(
                doc_instance=invoice,
                payload=payload,
                dropped_unsaved_rows=dropped_unsaved_rows,
                request=request,
                user=request.user,
            )

        except Exception:
            logger.exception(
                "apply_state failed for invoice_id=%s",
                invoice_id,
            )
            raise

    return UIResponseService().render(
        request=request,
        payload=context,
    )

# --------------------------------------------------
# INVOICE TOTALS
# --------------------------------------------------

@login_required
def invoice_totals(request, invoice_id):

    require_accounting_permission(
        request,
        "accounting.view_accountmove",
    )

    invoice = load_account_move(invoice_id, request)

    items = invoice.lines.filter(
        line_type=AccountMoveLine.LineType.PRODUCT
    )

    totals = TaxCalculatorService.calculate_document_taxes(items)

    return render(
        request,
        "accounting/move_templates/partials/move_totals.html",
        {"invoice": invoice, "totals": totals},
    )

# --------------------------------------------------
# POST INVOICE
# --------------------------------------------------
@require_POST
@login_required
def post_invoice_view(request, invoice_id):

    require_accounting_permission(
        request,
        "accounting.can_post_account_move",
    )

    detail_url = reverse(
        "accounting:invoice_create_or_detail",
        kwargs={"invoice_id": invoice_id},
    )

    credit_types = ("in_refund", "out_refund")

    try:
        with transaction.atomic():

            invoice = load_account_move(
                invoice_id,
                request,
                for_update=True,
            )

            if not invoice.has_items():
                return htmx_error(
                    request,
                    "Invoice has no items.",
                    detail_url,
                )


            result = state_service.transition(
                invoice,
                state_service.POSTED,
            )

            if not result.get("success"):
                raise ValidationError(
                    result.get("errors")
                    or "This Invoice cannot be posted right now."
                )

            if invoice.move_type in credit_types:
                post_refund_invoices(invoice, request.user)
            else:
                post_invoice(invoice, request.user)

            event = create_event(
                event_type=AccountingEventType.INVOICE_POSTED,
                payload={
                    "invoice_id": invoice.pk,
                    "invoice_number": invoice.name,
                    "partner_id": invoice.partner_id,
                    "amount": str(invoice.total_amount),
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
        return htmx_error(
            request,
            e.message if hasattr(e, "message") else str(e),
            detail_url,
        )

    except (Http404, PermissionDenied):
        raise

    except Exception:
        logger.exception(
            "Failed to post invoice %s",
            invoice_id,
        )

        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Invoice Posted Successfully",
        redirect_url=detail_url,
        target="#accounting-display",
    )


# --------------------------------------------------
# RESET INVOICE TO DRAFT
# --------------------------------------------------
@require_POST
@login_required
def reset_invoice(request, invoice_id):

    detail_url = reverse(
        "accounting:invoice_create_or_detail",
        kwargs={"invoice_id": invoice_id},
    )

    try:
        with transaction.atomic():

            invoice = load_account_move(
                invoice_id,
                request=request,
                for_update=True,
            )

            require_accounting_permission(
                request,
                "accounting.can_reverse_account_move",
            )

            previous_state = invoice.state

            result = state_service.transition(
                invoice,
                state_service.DRAFT,
            )

            if not result.get("success"):
                errors = result.get("errors")

                if isinstance(errors, dict):
                    error_messages = []

                    for field_errors in errors.values():
                        error_messages.extend(field_errors)

                    raise ValidationError(
                        error_messages
                        or "This invoice cannot be reset to draft right now."
                    )

                raise ValidationError(
                    errors
                    or "This invoice cannot be reset to draft right now."
                )

            reversal_move = None

            # Only posted invoices require an accounting reversal.
            if previous_state == state_service.POSTED:

                if invoice.reversal_of_id:
                    raise ValidationError(
                        "This invoice already has an accounting reversal."
                    )

                reversal_payload = create_payload(
                    ref=invoice.name,
                    reason="reset",
                    amount=str(invoice.amount_total),
                    source="move",
                    origin_id=invoice.pk,
                    origin_type="invoice",
                )

                reversal_move = reverse_move(
                    reversal_payload,
                    request.user,
                )

                active_deliveries = (
                    StockPicking.objects
                    .select_for_update()
                    .filter(account_move=invoice)
                    .exclude(status=StockPicking.Status.CANCELLED)
                )

                for delivery in active_deliveries:
                    delivery.cancel()

            invoice.reversal_of = reversal_move

            update_fields = ["state"]

            if reversal_move:
                update_fields.append("reversal_of")

            invoice.save(update_fields=update_fields)

            reverse_qty_invoiced(invoice)

            event = create_event(
                event_type=AccountingEventType.INVOICE_RESET_TO_DRAFT,
                payload={
                    "invoice_id": invoice.pk,
                    "invoice_number": invoice.name,
                    "partner_id": invoice.partner_id,
                    "previous_status": previous_state,
                    "new_status": state_service.DRAFT,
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

        return htmx_error(request, message, detail_url)

    except PermissionDenied:
        return htmx_error(
            request,
            "You do not have permission to reset this invoice.",
            detail_url,
        )

    except Http404:
        raise

    except Exception:
        logger.exception(
            "Failed to reset invoice %s to draft",
            invoice_id,
        )

        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Invoice reset to draft successfully.",
        redirect_url=detail_url,
        target="#accounting-display",
    )

# --------------------------------------------------
# REFRESH INVOICE
# --------------------------------------------------

@login_required
def refresh_invoice_view(request, invoice_id):

    require_accounting_permission(
        request,
        "accounting.view_accountmove",
    )

    invoice = load_account_move(
        invoice_id,
        request,
    )

    header_form = MoveForm(
        request.POST or None,
        instance=invoice,
        company=request.company,
    )

    formset = MoveLineFormSet(
        request.POST or None,
        instance=invoice,
        prefix="items",
        form_kwargs={"doc": invoice},
        queryset=AccountMoveLine.objects.filter(line_type=AccountMoveLine.LineType.PRODUCT),

    )

    context = _build_context(
        request=request,
        invoice=invoice,
        header_form=header_form,
        formset=formset,
    )

    if request.headers.get("HX-Request"):
        return render(
            request,
            "accounting/invoice_templates/partials/move_detail_partial.html",
            context,
        )

    return render(
        request,
        "accounting/invoice_templates/partials/move_detail.html",
        context,
    )

# --------------------------------------------------
# CANCEL INVOICE
# --------------------------------------------------
@require_POST
@login_required
def cancel_invoice(request, invoice_id):

    detail_url = reverse(
        "accounting:invoice_create_or_detail",
        kwargs={"invoice_id": invoice_id},
    )

    # Check the permission before touching the row.
    require_accounting_permission(
        request,
        "accounting.can_cancel_account_move",
    )

    try:
        with transaction.atomic():

            invoice = load_account_move(
                invoice_id,
                request=request,
                for_update=True,
            )

            # Snapshot under the row lock, BEFORE the transition changes it.
            previous_state = invoice.state
            was_posted = previous_state == AccountMove.State.POSTED

            # Reversing a posted accounting entry needs an extra permission.
            if was_posted:
                require_accounting_permission(
                    request,
                    "accounting.can_reverse_account_move",
                )

            result = state_service.transition(
                invoice,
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
                        or "This invoice cannot be cancelled right now."
                    )

                raise ValidationError(
                    errors or "This invoice cannot be cancelled right now."
                )



            reversal_move = None

            # Only an invoice that was POSTED has journal entries, deliveries
            # and invoiced quantities to undo. Cancelling a draft just changes
            # its state: no reversal, no delivery changes, no quantity rollback.
            if was_posted:

                if invoice.reversal_of_id:
                    raise ValidationError(
                        "This invoice already has an accounting reversal."
                    )

                reversal_move = reverse_move(
                    create_payload(
                        ref=invoice.name,
                        reason="cancelled",
                        amount=str(invoice.amount_total),
                        source="move",
                        origin_id=invoice.pk,
                        origin_type="invoice",
                    ),
                    request.user,
                )

                invoice.reversal_of = reversal_move

            update_fields = ["state"]
            if reversal_move:
                update_fields.append("reversal_of")


            invoice.save(update_fields=update_fields)

            if was_posted:
                reverse_qty_invoiced(invoice)

            event = create_event(
                event_type=AccountingEventType.INVOICE_CANCELLED,
                payload={
                    "invoice_id": invoice.pk,
                    "invoice_number": invoice.name,
                    "partner_id": invoice.partner_id,
                    "previous_state": previous_state,
                    "new_state": state_service.CANCELLED,
                    "account_move_reversed": bool(reversal_move),
                    "reversal_move_id": reversal_move.pk if reversal_move else None,
                },
                user_id=request.user.pk,
                source="htmx" if request.headers.get("HX-Request") else "web",
            )

            transaction.on_commit(lambda: dispatch(event))

    except ValidationError as e:
        message = " ".join(e.messages) if hasattr(e, "messages") else str(e)
        return htmx_error(request, message, detail_url)

    except PermissionDenied:
        return htmx_error(
            request,
            "You do not have permission to cancel this invoice.",
            detail_url,
        )

    except Http404:
        raise

    except Exception:
        logger.exception("Failed to cancel invoice %s", invoice_id)
        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Invoice cancelled successfully.",
        redirect_url=detail_url,
        target="#accounting-display",      # was "#invoice-display"
    )

# --------------------------------------------------
# DELETE INVOICE
# --------------------------------------------------
@require_POST
@login_required
def delete_invoice_view(request, invoice_id):

    require_accounting_permission(
        request,
        "accounting.delete_accountmove",
    )

    detail_url = reverse(
        "accounting:invoice_create_or_detail",
        kwargs={"invoice_id": invoice_id},
    )

    # Where to go after the delete. Worked out from the invoice itself
    # (not from a ?invoice_type= query string the button never sends).
    redirect_url = reverse("accounting:customer_invoices")

    try:
        with transaction.atomic():

            move = load_account_move(
                invoice_id,
                request,
                for_update=True,
            )

            list_view = INVOICE_TYPE_REDIRECTS.get(move.move_type)
            if list_view:
                redirect_url = reverse(list_view[0])

            if not state_service.can_delete(move):
                raise ValidationError(
                    "This invoice cannot be deleted right now."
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
                source="htmx" if request.headers.get("HX-Request") else "web",
            )

            transaction.on_commit(lambda: dispatch(event))

    except ValidationError as exc:
        message = " ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        return htmx_error(request, message, detail_url)

    except (Http404, PermissionDenied):
        raise

    except Exception:
        logger.exception("Failed to delete invoice %s", invoice_id)
        return htmx_error(
            request,
            "Something went wrong. Please try again.",
            detail_url,
        )

    return htmx_success(
        request,
        message="Invoice Deleted Successfully",
        redirect_url=redirect_url,
        target="#accounting-display",
    )



