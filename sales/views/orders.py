
from datetime import timedelta
from decimal import Decimal
import logging

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Sum, Count, Q
from django.shortcuts import render
from django.utils import timezone

from core.utils.company_roles import has_company_permission
from sales.models import SalesOrder
from sales.utils.permissions import (
    require_sales_permission,
    _sales_permissions,
)

logger = logging.getLogger('sales.invoice')


def _build_context(request, orders):

    summary = orders.aggregate(
        total_amount=Sum('amount_total'),

        paid_amount=Sum(
            'amount_total',
            filter=Q(payment_state='paid')
        ),

        unpaid_amount=Sum(
            'amount_total',
            filter=Q(payment_state='not_paid')
        ),

        total_count=Count('id'),

        paid_count=Count(
            'id',
            filter=Q(payment_state='paid')
        ),

        unpaid_count=Count(
            'id',
            filter=Q(payment_state='not_paid')
        ),

        draft_count=Count(
            'id',
            filter=Q(status='DRAFT')
        ),

        posted_count=Count(
            'id',
            filter=Q(status='CONFIRMED')
        ),

        completed_count=Count(
            'id',
            filter=Q(status='SENT')
        ),

        cancelled_count=Count(
            'id',
            filter=Q(status='DONE')
        ),
    )

    summary = {
        key: (
            value if value is not None else
            (Decimal('0') if 'amount' in key else 0)
        )
        for key, value in summary.items()
    }

    orders = orders.order_by('-created_at')

    paginator = Paginator(orders, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    return {
        'orders': page_obj,
        'summary': summary,
    }


@login_required
def sales_orders_list(request):

    # --------------------------------------------------
    # VIEW PERMISSION
    # --------------------------------------------------

    require_sales_permission(
        request,
        'sales.view_salesorder'
    )

    # --------------------------------------------------
    # RECORD VISIBILITY PERMISSION
    # --------------------------------------------------

    can_view_all = has_company_permission(
        request.user,
        request.company,
        'sales.can_view_all_sales_orders'
    )

    # --------------------------------------------------
    # COMPANY-SCOPED ORDERS
    # --------------------------------------------------

    orders = (
        SalesOrder.objects
        .filter(company=request.company)
        .select_related('partner', 'created_by')
        .prefetch_related('pickings')
    )

    # --------------------------------------------------
    # RESTRICT NORMAL USERS TO THEIR OWN ORDERS
    # --------------------------------------------------

    if not can_view_all:
        orders = orders.filter(
            created_by=request.user
        )

    # --------------------------------------------------
    # SEARCH
    # --------------------------------------------------

    search_order = request.GET.get('search_order')

    if search_order:
        orders = orders.filter(
            Q(order_number__icontains=search_order) |
            Q(partner__name__icontains=search_order)
        )

    # --------------------------------------------------
    # STATUS
    # --------------------------------------------------

    order_status = request.GET.get('order_status')

    if order_status:
        orders = orders.filter(status=order_status)

    # --------------------------------------------------
    # DATE FILTER
    # --------------------------------------------------

    today = timezone.localdate()

    preset = request.GET.get('preset')
    target_date = request.GET.get('target_date')

    if target_date:
        orders = orders.filter(issue_date=target_date)

    elif preset == 'Today':
        orders = orders.filter(issue_date=today)

    elif preset == 'ThisWeek':
        week_start = today - timedelta(days=today.weekday())

        orders = orders.filter(
            issue_date__gte=week_start,
            issue_date__lte=today
        )

    elif preset == 'ThisMonth':
        orders = orders.filter(
            issue_date__year=today.year,
            issue_date__month=today.month
        )

    elif preset == 'ThisYear':
        orders = orders.filter(
            issue_date__year=today.year
        )

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    context = _build_context(request, orders)

    context.update({
        'permissions': _sales_permissions(request),
        'can_view_all': can_view_all,
    })

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    if request.headers.get('HX-Request'):
        return render(
            request,
            'sales/partials/orders_table.html',
            context
        )

    return render(
        request,
        'sales/orders_list.html',
        context
    )
