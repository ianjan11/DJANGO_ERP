from django.shortcuts import render
from django.contrib.auth.decorators import login_required

from sales.utils.permissions import (
    require_sales_permission,
    _sales_permissions,
)
from core.utils.company_roles import has_company_permission


@login_required
def sales_dashboard(request):
    # User must have permission to view sales orders/dashboard data.
    require_sales_permission(request, "sales.view_salesorder")

    # Record-level visibility.
    can_view_all_sales_orders = has_company_permission(
        request.user,
        request.company,
        "sales.can_view_all_sales_orders",
    )

    context = {
        **_sales_permissions(request),
        "can_view_all_sales_orders": can_view_all_sales_orders,
    }

    if request.headers.get("HX-Request"):
        return render(
            request,
            "sales/partials/dashboard_content.html",
            context,
        )

    return render(
        request,
        "sales/sales_dashboard.html",
        context,
    )