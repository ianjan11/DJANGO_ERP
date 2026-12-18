
import logging

from django.contrib.auth.decorators import login_required
from django.http.response import Http404
from django.urls import reverse

from accounting.services.invoice.order_to_invoice import order_to_invoice
from core.utils.company_roles import has_company_permission
from sales.services import load_sales_order
from sales.utils.permissions import require_sales_permission

logger = logging.getLogger('sales.invoice')


@login_required
def sales_to_invoice_view(request, order_id, transaction=None):

    # --------------------------------------------------
    # PERMISSION
    # --------------------------------------------------

    require_sales_permission(
        request,
        "sales.can_view_sale_invoice",
    )

    # --------------------------------------------------
    # LOAD COMPANY-SCOPED ORDER
    # --------------------------------------------------

    order = load_sales_order(
        order_id=order_id,
        request=request,
    )

    # --------------------------------------------------
    # RECORD VISIBILITY
    # --------------------------------------------------

    can_view_all = has_company_permission(
        request.user,
        request.company,
        "sales.can_view_all_sales_orders",
    )

    if not can_view_all and order.created_by_id != request.user.id:
        raise Http404("Sales order not found.")

    # --------------------------------------------------
    # INVOICE
    # --------------------------------------------------

    detail_url = reverse(
        "sales:sales_order_create_or_detail",
        kwargs={"order_id": order_id},
    )

    return order_to_invoice(
        request,
        order_id=order_id,
        origin_type="sales_order",
        detail_url=detail_url,
        target="#sales-display",
    )
