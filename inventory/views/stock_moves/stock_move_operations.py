import logging

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from core.utils.template_resolver import resolve_template
from inventory.models import StockMoveLine, StockPicking
from inventory.utils.permissions import require_inventory_permission


logger = logging.getLogger(__name__)


# ==========================================================
# OPERATIONS CONTEXT
# ==========================================================

def _build_context(request, picking, lines_queryset):

    # --------------------------------------------------
    # SEARCH
    # --------------------------------------------------

    search_lines = (request.GET.get("search_lines") or "").strip()

    if search_lines:
        lines_queryset = lines_queryset.filter(
            Q(product__name__icontains=search_lines)
            | Q(dest_location__name__icontains=search_lines)
            | Q(source_location__name__icontains=search_lines)
            | Q(lot__name__icontains=search_lines)
        )

    # --------------------------------------------------
    # PAGINATION
    # --------------------------------------------------

    paginator = Paginator(lines_queryset, 10)

    page_obj = paginator.get_page(
        request.GET.get("page")
    )

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    return {
        "picking": picking,
        "lines": page_obj,
        "back_url": reverse(
            "inventory:picking_detail",
            kwargs={"picking_id": picking.pk},
        ),
        "back_label": "Return to source",
    }


# ==========================================================
# STOCK MOVE OPERATIONS
# ==========================================================

@login_required
@require_GET
def stock_move_operations(request, picking_id):
    """
    Displays physical stock operations (bin allocations,
    lot numbers and quantities done) for a picking.
    """

    require_inventory_permission(
        request,
        "inventory.view_stockmove",
    )

    picking = get_object_or_404(
        StockPicking.objects.filter(
            company=request.company,
        ),
        pk=picking_id,
    )

    # --------------------------------------------------
    # MOVE LINES
    # --------------------------------------------------

    lines_queryset = (
        StockMoveLine.objects.filter(
            move__picking=picking,
        )
        .select_related(
            "product",
            "source_location",
            "dest_location",
            "lot",
            "product_uom",
            "move",
        )
        .order_by("-created_at")
    )

    context = _build_context(
        request,
        picking,
        lines_queryset,
    )

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    template = resolve_template(
        request,
        search_template="inventory/move_operations/partials/move_operations_table.html",
        partial_template="inventory/move_operations/partials/move_operations_partial.html",
        main_template="inventory/move_operations/move_operations.html",
    )

    return render(request, template, context)

