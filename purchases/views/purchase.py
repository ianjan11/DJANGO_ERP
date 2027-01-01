
from datetime import timedelta
from decimal import Decimal
import logging

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import render
from django.utils import timezone

from core.services.tax_engine import TaxCalculatorService
from core.utils.company_roles import has_company_permission
from core.utils.template_resolver import resolve_template
from purchases.models import PurchaseOrder
from purchases.utils.permissions import (
    require_purchase_permission,
    _purchase_permissions,
)


logger = logging.getLogger("purchases.invoice")


# ============================================================
# BUILD LIST CONTEXT
# ============================================================

def _build_context(request, purchases):

    summary = purchases.aggregate(
        total_count=Count("id"),

        pending_count=Count(
            "id",
            filter=Q(status="PENDING"),
        ),

        confirmed_count=Count(
            "id",
            filter=Q(status="CONFIRMED"),
        ),

        partially_received_count=Count(
            "id",
            filter=Q(status="PARTIALLY_RECEIVED"),
        ),

        received_count=Count(
            "id",
            filter=Q(status="RECEIVED"),
        ),

        cancelled_count=Count(
            "id",
            filter=Q(status="CANCELLED"),
        ),

        returned_count=Count(
            "id",
            filter=Q(status="RETURNED"),
        ),
    )

    summary = {
        key: value if value is not None else 0
        for key, value in summary.items()
    }

    purchases = purchases.order_by("-created_at")

    paginator = Paginator(purchases, 10)
    page_obj = paginator.get_page(request.GET.get("page"))



    return {
        "purchases": page_obj,
        "summary": summary,
    }


# ============================================================
# PURCHASE ORDER LIST
# ============================================================

@login_required
def purchases_list(request):

    # --------------------------------------------------------
    # VIEW PERMISSION
    # --------------------------------------------------------

    require_purchase_permission(
        request,
        "purchases.view_purchaseorder",
    )

    # --------------------------------------------------------
    # RECORD VISIBILITY PERMISSION
    # --------------------------------------------------------

    can_view_all = has_company_permission(
        request.user,
        request.company,
        "purchases.can_view_all_purchase_orders",
    )

    # --------------------------------------------------------
    # COMPANY-SCOPED PURCHASE ORDERS
    # --------------------------------------------------------

    purchases = (
        PurchaseOrder.objects
        .filter(company=request.company)
        .select_related("partner", "created_by")
        .prefetch_related("lines")
    )

    # --------------------------------------------------------
    # RESTRICT NORMAL USERS TO THEIR OWN PURCHASE ORDERS
    # --------------------------------------------------------

    if not can_view_all:
        purchases = purchases.filter(
            created_by=request.user,
        )

    # --------------------------------------------------------
    # SEARCH
    # --------------------------------------------------------

    search_purchase = request.GET.get("search_purchase")

    if search_purchase:
        purchases = purchases.filter(
            Q(reference__icontains=search_purchase)
            | Q(partner__name__icontains=search_purchase)
        )

    # --------------------------------------------------------
    # STATUS
    # --------------------------------------------------------

    purchase_status = request.GET.get("purchase_status")

    if purchase_status:
        purchases = purchases.filter(
            status=purchase_status,
        )

    # --------------------------------------------------------
    # DATE FILTER
    # --------------------------------------------------------

    today = timezone.localdate()

    preset = request.GET.get("preset")
    target_date = request.GET.get("target_date")

    if target_date:
        purchases = purchases.filter(
            issue_date=target_date,
        )

    elif preset == "Today":
        purchases = purchases.filter(
            issue_date=today,
        )

    elif preset == "ThisWeek":
        week_start = today - timedelta(days=today.weekday())

        purchases = purchases.filter(
            issue_date__gte=week_start,
            issue_date__lte=today,
        )

    elif preset == "ThisMonth":
        purchases = purchases.filter(
            issue_date__year=today.year,
            issue_date__month=today.month,
        )

    elif preset == "ThisYear":
        purchases = purchases.filter(
            issue_date__year=today.year,
        )

    # --------------------------------------------------------
    # CONTEXT
    # --------------------------------------------------------

    context = _build_context(request, purchases)

    context.update({
        "permissions": _purchase_permissions(request),
        "can_view_all": can_view_all,
    })

    # --------------------------------------------------------
    # RESPONSE
    # --------------------------------------------------------

    template = resolve_template(
        request,
        search_template="purchases/partials/purchases_table.html",
        partial_template="purchases/partials/purchases_partial.html",
        main_template="purchases/purchases_list.html",
    )

    return render(request, template, context)


