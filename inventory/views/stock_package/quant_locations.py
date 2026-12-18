
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from inventory.models import Product
from inventory.utils.permissions import require_inventory_permission


@login_required
@require_GET
def stock_locations(request, product_id):
    """
    Display the stock quantities and locations for a product
    belonging to the active company.
    """

    require_inventory_permission(
        request,
        "inventory.view_product",
    )

    require_inventory_permission(
        request,
        "inventory.view_stocklocation",
    )

    company = request.company

    product = get_object_or_404(
        Product.objects.filter(company=company),
        pk=product_id,
    )

    stock_quants = (
        product.quants
        .filter(
            company=company,
            location__company=company,
        )
        .select_related(
            "product",
            "product__uom",
            "location",
            "lot",
            "package",
        )
        .order_by(
            "location__complete_name",
        )
    )

    context = {
        "product": product,
        "stock_quants": stock_quants,
        "back_url": reverse(
            "inventory:stock_detail",
            args=[product_id],
        ),
    }

    if request.headers.get("HX-Request"):
        return render(
            request,
            "inventory/stock/partials/quant_locations_partial.html",
            context,
        )

    return render(
        request,
        "inventory/stock/quant_locations.html",
        context,
    )
