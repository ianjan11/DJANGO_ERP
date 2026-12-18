
import logging
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import render
from django.utils import timezone

from accounting.forms import PaymentForm
from accounting.models import Journal, Payment
from accounting.utils.permissions import (
    require_accounting_permission,
    _accounting_permissions,
)
from core.models import Currency, Partner


logger = logging.getLogger(__name__)


@login_required
def customer_payments(request):
    return get_payments(request, "customer")


@login_required
def vendor_payments(request):
    return get_payments(request, "supplier")


@login_required
def get_payments(request, partner_type):

    require_accounting_permission(
        request,
        "accounting.view_payment",
    )

    payments = (
        Payment.objects
        .filter(
            partner_type=partner_type,
            company=request.company,
        )
        .select_related(
            "partner",
            "journal",
            "currency",
            "company",
        )
        .order_by("-date", "-id")
    )

    today = timezone.now().date()

    # Search
    search_payments = request.GET.get("search_payments")

    if search_payments:
        payments = payments.filter(
            Q(payment_number__icontains=search_payments)
            | Q(partner__name__icontains=search_payments)
        )

    # Payment state
    payment_state = request.GET.get("payment_state")

    if payment_state:
        payments = payments.filter(state=payment_state)

    # Date filters
    preset = request.GET.get("preset")
    target_date = request.GET.get("target_date")

    if target_date:
        payments = payments.filter(created_at=target_date)

    elif preset == "Today":
        payments = payments.filter(created_at=today)

    elif preset == "ThisWeek":
        week_start = today - timedelta(days=today.weekday())

        payments = payments.filter(
            created_at__gte=week_start,
        )

    elif preset == "ThisMonth":
        payments = payments.filter(
            created_at__year=today.year,
            created_at__month=today.month,
        )

    elif preset == "ThisYear":
        payments = payments.filter(
            created_at__year=today.year,
        )

    context = _build_context(
        request,
        payments,
        partner_type,
    )

    if request.headers.get("HX-Request"):
        return render(
            request,
            "accounting/payments_templates/partials/table.html",
            context,
        )

    return render(
        request,
        "accounting/payments_templates/payments_list.html",
        context,
    )


def _build_context(request, payments, partner_type):

    partners = Partner.objects.filter(
        is_active=True,
        company=request.company,
    )

    journals = Journal.objects.filter(
        company=request.company,
        type__in=["CASH", "BANK"],
    )

    currencies = Currency.objects.all()

    payment_form = PaymentForm(
        user=request.user,
    )

    paginator = Paginator(payments, 10)

    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    summary = payments.aggregate(
        total_count=Count("id"),
        draft_count=Count(
            "id",
            filter=Q(state="DRAFT"),
        ),
        posted_count=Count(
            "id",
            filter=Q(state="POSTED"),
        ),
        reconciled_count=Count(
            "id",
            filter=Q(state="RECONCILED"),
        ),
        cancelled_count=Count(
            "id",
            filter=Q(state="CANCELLED"),
        ),
    )

    return {
        "payments": page_obj,
        "summary": summary,
        "partner_type": partner_type,
        "partners": partners,
        "journals": journals,
        "currencies": currencies,
        "payment_form": payment_form,
        "accounting_permissions": _accounting_permissions(request),
    }


@login_required
def refresh_payments(request):

    partner_type = request.GET.get("partner_type")

    return get_payments(
        request,
        partner_type,
    )
