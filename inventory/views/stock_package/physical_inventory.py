
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET

from core.utils.template_resolver import resolve_template
from inventory.forms import (
    StockRelocateForm,
    PhysicalAdjustmentForm,
)

from inventory.models import (
    StockLocation,
    StockQuant,
)

from inventory.services.stock.load_product import load_product

from inventory.utils.permissions import (
    require_inventory_permission,
    _inventory_permissions,
)


@login_required
@require_GET
def physical_inventory_views(request, product_id=None):
    """
    List stock quants for physical inventory counting
    and adjustments within the active company.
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

    location_id = request.GET.get("location_id")
    search_query = (request.GET.get("search") or "").strip()

    # ---------------------------------------------------------
    # PRODUCT
    # ---------------------------------------------------------
    product = None

    if product_id:
        product = load_product(
            product_id=product_id,
            request=request,
        )

    # ---------------------------------------------------------
    # STOCK QUANTS
    # ---------------------------------------------------------
    quants = (
        StockQuant.objects
        .filter(
            company=company,
            product__company=company,
            location__company=company,
        )
        .select_related(
            "product",
            "product__uom",
            "location",
            "package",
            "lot",
        )
        .order_by(
            "location__complete_name",
            "product__name",
        )
    )

    if product:
        quants = quants.filter(product=product)

    # ---------------------------------------------------------
    # LOCATION FILTER
    # ---------------------------------------------------------
    if location_id:
        # Only accept a location belonging to the active company.
        selected_location = StockLocation.objects.filter(
            company=company,
            pk=location_id,
        ).first()

        if selected_location:
            quants = quants.filter(
                Q(location=selected_location)
                | Q(location__parent=selected_location)
            )
        else:
            quants = quants.none()

    # ---------------------------------------------------------
    # SEARCH
    # ---------------------------------------------------------
    if search_query:
        quants = quants.filter(
            Q(product__name__icontains=search_query)
            | Q(product__sku__icontains=search_query)
            | Q(location__name__icontains=search_query)
            | Q(lot__name__icontains=search_query)
        )

    # ---------------------------------------------------------
    # INTERNAL LOCATIONS
    # ---------------------------------------------------------
    locations = (
        StockLocation.objects
        .filter(
            company=company,
            usage=StockLocation.Usage.INTERNAL,
        )
        .order_by("complete_name")
    )

    # ---------------------------------------------------------
    # FORMS
    # ---------------------------------------------------------
    relocation_form = StockRelocateForm(
        company=company,
    )

    adjustment_form = PhysicalAdjustmentForm()

    # ---------------------------------------------------------
    # PERMISSIONS
    # ---------------------------------------------------------
    permissions = _inventory_permissions(request)

    # ---------------------------------------------------------
    # CONTEXT
    # ---------------------------------------------------------
    context = {
        "quants": quants,
        "locations": locations,
        "selected_location": location_id,
        "search_query": search_query,

        "relocation_form": relocation_form,
        "adjustment_form": adjustment_form,

        "permissions": permissions,

        "product": product,

        "back_url": (
            reverse(
                "inventory:stock_detail",
                args=[product.pk],
            )
            if product
            else None
        ),
    }

    # ---------------------------------------------------------
    # RESPONSE
    # ---------------------------------------------------------
    template = resolve_template(
        request,
        search_template="inventory/physical_inventory/partials/physical_inventory_table.html",
        partial_template="inventory/physical_inventory/partials/physical_inventory_partial.html",
        main_template="inventory/physical_inventory/physical_inventory.html",
    )

    return render(request, template, context)