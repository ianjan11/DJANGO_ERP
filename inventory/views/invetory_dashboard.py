from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.http import require_GET

from inventory.utils.permissions import (
    require_inventory_permission,
    _inventory_permissions,
)


@login_required
@require_GET
def inventory_dashboard(request):
    # This endpoint combines product, stock movement and picking data.
    require_inventory_permission(request, "inventory.view_product")
    require_inventory_permission(request, "inventory.view_stockmove")
    require_inventory_permission(request, "inventory.view_stockpicking")

    context = {
        "permissions": _inventory_permissions(request),
    }

    if request.headers.get("HX-Request"):
        return render(
            request,
            "inventory/partials/dashboard_contents.html",
            context,
        )

    return render(
        request,
        "inventory/inventory_dashboard.html",
        context,
    )