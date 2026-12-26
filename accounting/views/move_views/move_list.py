import logging
from datetime import timedelta

from django.core.paginator import Paginator
from django.db.models import Sum, Count, Q
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.utils import timezone

from accounting.models import AccountMove
from accounting.utils.permissions import (
    require_accounting_permission,
    _accounting_permissions,
)


logger = logging.getLogger("accounting.invoice")

T = AccountMove.MoveType

ORDER_MOVE_TYPES = {
    "sale_order": [T.OUT_INVOICE, T.OUT_REFUND],
    "purchase_order": [T.IN_INVOICE, T.IN_REFUND],
}


def get_invoices(request, move_type=None):

    require_accounting_permission(request, "accounting.view_accountmove")

    invoices = (
        AccountMove.objects
        .filter(company=request.company)
        .select_related("partner", "created_by")
    )

    # ---------------- Order or list type ----------------
    order_param = next((p for p in ORDER_MOVE_TYPES if p in request.GET), None)

    if order_param:
        move_types = ORDER_MOVE_TYPES[order_param]
        order_id = request.GET[order_param]
        if order_id.isdecimal():
            invoices = invoices.filter(origin_id=order_id, move_type__in=move_types)
        else:
            invoices = invoices.none()
        move_type = move_types[0]      # the template still gets a list type
    else:
        invoices = invoices.filter(move_type=move_type)

    today = timezone.now().date()

    # ---------------- Search ----------------
    search_invoice = request.GET.get("search_invoice")
    if search_invoice:
        invoices = invoices.filter(
            Q(name__icontains=search_invoice) |
            Q(partner__name__icontains=search_invoice)
        )

    # ---------------- Status ----------------
    invoice_status = request.GET.get("invoice_status")
    if invoice_status:
        invoices = invoices.filter(state=invoice_status.lower())

    # ---------------- Date filters ----------------
    preset = request.GET.get("preset")
    target_date = request.GET.get("target_date")

    if target_date:
        invoices = invoices.filter(issue_date=target_date)
    elif preset == "Today":
        invoices = invoices.filter(issue_date=today)
    elif preset == "ThisWeek":
        week_start = today - timedelta(days=today.weekday())
        invoices = invoices.filter(issue_date__gte=week_start)
    elif preset == "ThisMonth":
        invoices = invoices.filter(issue_date__year=today.year, issue_date__month=today.month)
    elif preset == "ThisYear":
        invoices = invoices.filter(issue_date__year=today.year)

    # ---------------- Pagination ----------------
    invoices = invoices.order_by("-created_at")
    page_obj = Paginator(invoices, 10).get_page(request.GET.get("page"))

    # ---------------- Summary ----------------
    summary = invoices.aggregate(
        total_amount=Sum("amount_total"),
        paid_amount=Sum("amount_total", filter=Q(payment_state="paid")),
        unpaid_amount=Sum("amount_total", filter=Q(payment_state="not_paid")),
        total_count=Count("id"),
        paid_count=Count("id", filter=Q(payment_state="paid")),
        unpaid_count=Count("id", filter=Q(payment_state="not_paid")),
        draft_count=Count("id", filter=Q(state="draft")),
        posted_count=Count("id", filter=Q(state="posted")),
        cancelled_count=Count("id", filter=Q(state="cancelled")),
    )

    context = {
        "invoices": page_obj,
        "summary": summary,
        "invoice_type": move_type,
        "accounting_permissions": _accounting_permissions(request),
    }

    template = (
        "accounting/move_templates/partials/move_table.html"
        if request.headers.get("HX-Request")
        else "accounting/move_templates/move_list.html"
    )
    return render(request, template, context)
# ---------------- Customer invoices ----------------

@login_required
def customer_invoices(request):
    return get_invoices(request, "out_invoice")

# ---------------- Vendor invoices ----------------

@login_required
def vendor_invoices(request):
    return get_invoices(request, "in_invoice")

# ---------------- Customer credit notes ----------------

@login_required
def customer_credit_notes_view(request):
    return get_invoices(request, "out_refund")


# ---------------- Vendor credit notes ----------------

@login_required
def vendor_credit_notes_view(request):
    return get_invoices(request, "in_refund")