from django.shortcuts import render
from django.contrib.auth.decorators import login_required

from purchases.utils.permissions import (
    require_purchase_permission,
    _purchase_permissions,
)
from core.utils.company_roles import has_company_permission


@login_required
def purchases_dashboard(request):
    # User must have permission to view purchase orders/dashboard data.
    require_purchase_permission(
        request,
        "purchases.view_purchaseorder",
    )

    # Record-level visibility.
    can_view_all_purchase_orders = has_company_permission(
        request.user,
        request.company,
        "purchases.can_view_all_purchase_orders",
    )

    context = {
        **_purchase_permissions(request),
        "can_view_all_purchase_orders": can_view_all_purchase_orders,
    }

    if request.headers.get("HX-Request"):
        return render(
            request,
            "purchases/partials/dashboard_content.html",
            context,
        )

    return render(
        request,
        "purchases/purchases_dashboard.html",
        context,
    )