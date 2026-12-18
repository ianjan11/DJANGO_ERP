import logging

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.urls import reverse

from accounting.services.invoice.order_to_invoice import order_to_invoice
from core.utils.company_roles import has_company_permission
from purchases.services.purchase_order_loader import load_purchase_order
from purchases.utils.permissions import require_purchase_permission

logger = logging.getLogger("purchases.invoice")


@login_required
def purchase_to_invoice_view(request, purchase_id, transaction=None):

    # --------------------------------------------------
    # PERMISSION
    # --------------------------------------------------

    require_purchase_permission(
        request,
        "purchases.can_view_purchase_invoice",
    )

    # --------------------------------------------------
    # LOAD COMPANY-SCOPED PURCHASE ORDER
    # --------------------------------------------------

    purchase = load_purchase_order(
        purchase_id=purchase_id,
        request=request,
    )

    # --------------------------------------------------
    # RECORD VISIBILITY
    # --------------------------------------------------

    can_view_all = has_company_permission(
        request.user,
        request.company,
        "purchases.can_view_all_purchase_orders",
    )

    if not can_view_all and purchase.created_by_id != request.user.id:
        raise Http404("Purchase order not found.")

    # --------------------------------------------------
    # INVOICE
    # --------------------------------------------------

    detail_url = reverse(
        "purchases:purchase_create_or_detail",
        kwargs={"purchase_id": purchase_id},
    )

    return order_to_invoice(
        request,
        order_id=purchase_id,
        origin_type="purchase_order",
        detail_url=detail_url,
        target="#purchases-display",
    )