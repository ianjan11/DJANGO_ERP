from datetime import timedelta
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q, Count
from django.shortcuts import render, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from core.utils.template_resolver import resolve_template
from inventory.models import StockMove, Product
from inventory.utils.permissions import (
    require_inventory_permission,
    _inventory_permissions,
)


@login_required
@require_GET
@never_cache
def stock_move_history(request, product_id):
    """
    Display stock movement history for a product belonging
    to the active company.
    """

    require_inventory_permission(
        request,
        "inventory.view_product",
    )

    require_inventory_permission(
        request,
        "inventory.view_stockmove",
    )

    company = request.company

    # ---------------------------------------------------------
    # PRODUCT
    # ---------------------------------------------------------
    product = get_object_or_404(
        Product.objects.filter(company=company),
        pk=product_id,
    )

    # ---------------------------------------------------------
    # STOCK MOVES
    # Always scope by company and selected product first.
    # ---------------------------------------------------------
    stock_moves = (
        StockMove.objects
        .filter(
            company=company,
            product=product,
        )
        .select_related(
            "product",
            "warehouse",
            "source_location",
            "dest_location",
        )
        .order_by("-created_at", "-pk")
    )

    today = timezone.localdate()

    # ---------------------------------------------------------
    # SEARCH
    # ---------------------------------------------------------
    search = (
        request.GET.get("product_search") or ""
    ).strip()

    if search:
        stock_moves = stock_moves.filter(
            Q(product__name__icontains=search)
            | Q(product__sku__icontains=search)
            | Q(picking_type__name__icontains=search)
            | Q(lot__name__icontains=search)
            | Q(product_uom__name__icontains=search)

        )

    # ---------------------------------------------------------
    # STATUS
    # ---------------------------------------------------------
    move_status = request.GET.get("move_status")

    if move_status:
        stock_moves = stock_moves.filter(
            status=move_status,
        )

    # ---------------------------------------------------------
    # MOVE TYPE
    # ---------------------------------------------------------
    move_type = request.GET.get("move_type")

    if move_type:
        stock_moves = stock_moves.filter(
            move_type=move_type,
        )

    # ---------------------------------------------------------
    # DATE FILTERS
    # ---------------------------------------------------------
    preset = request.GET.get("preset")
    target_date = request.GET.get("target_date")

    if target_date:
        stock_moves = stock_moves.filter(
            created_at__date=target_date,
        )

    elif preset == "Today":
        stock_moves = stock_moves.filter(
            created_at__date=today,
        )

    elif preset == "ThisWeek":
        week_start = today - timedelta(
            days=today.weekday()
        )

        stock_moves = stock_moves.filter(
            created_at__date__gte=week_start,
            created_at__date__lte=today,
        )

    elif preset == "ThisMonth":
        stock_moves = stock_moves.filter(
            created_at__year=today.year,
            created_at__month=today.month,
        )

    elif preset == "ThisYear":
        stock_moves = stock_moves.filter(
            created_at__year=today.year,
        )

    # ---------------------------------------------------------
    # SUMMARY
    # Aggregate before pagination.
    # Summary respects all active filters.
    # ---------------------------------------------------------
    summary = stock_moves.aggregate(
        total_count=Count("id"),

        draft_count=Count(
            "id",
            filter=Q(status="DRAFT"),
        ),

        waiting_count=Count(
            "id",
            filter=Q(status="WAITING"),
        ),

        confirmed_count=Count(
            "id",
            filter=Q(status="CONFIRMED"),
        ),

        partial_available_count=Count(
            "id",
            filter=Q(status="PARTIALLY_AVAILABLE"),
        ),

        assigned_count=Count(
            "id",
            filter=Q(status="ASSIGNED"),
        ),

        completed_count=Count(
            "id",
            filter=Q(status="COMPLETED"),
        ),

        cancelled_count=Count(
            "id",
            filter=Q(status="CANCELLED"),
        ),
    )

    # ---------------------------------------------------------
    # PAGINATION
    # ---------------------------------------------------------
    paginator = Paginator(
        stock_moves,
        15,
    )

    stock_moves_page = paginator.get_page(
        request.GET.get("page")
    )

    # ---------------------------------------------------------
    # CONTEXT
    # ---------------------------------------------------------
    context = {
        "stock_moves": stock_moves_page,
        "summary": summary,
        "product": product,

        "back_url": reverse(
            "inventory:stock_detail",
            args=[product_id],
        ),

        "permissions": _inventory_permissions(request),
    }

    # ---------------------------------------------------------
    # RESPONSE
    # ---------------------------------------------------------
    template = resolve_template(
        request,
        search_template="inventory/stock/partials/stock_move_history_table.html",
        partial_template="inventory/stock/partials/stock_move_history_partial.html",
        main_template="inventory/stock/stock_move_history.html",
    )

    return render(request, template, context)
