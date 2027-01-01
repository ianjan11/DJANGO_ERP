
from datetime import date, timedelta
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import render
from django.urls import reverse, NoReverseMatch
from django.utils import timezone

from core.utils.company_roles import has_company_permission
from core.utils.template_resolver import resolve_template

from inventory.models import StockPicking, StockPickingType, StockLocation
from inventory.utils.permissions import _inventory_permissions


logger = logging.getLogger("inventory.picking")


# ==========================================================
# PICKING TYPE MAPPING
# ==========================================================

PICKING_TYPE_MAPPING = {
    "incoming": StockPickingType.Code.INCOMING,
    "outgoing": StockPickingType.Code.OUTGOING,
    "return": StockPickingType.Code.RETURN,
    "internal": StockPickingType.Code.INTERNAL,

    "Receipts": StockPickingType.Code.INCOMING,
    "Delivery Orders": StockPickingType.Code.OUTGOING,
    "Returns": StockPickingType.Code.RETURN,
    "Internal Transfers": StockPickingType.Code.INTERNAL,
}


PICKING_LIST_URLS = {
    "incoming": ("inventory:receipt_list", "Receipts"),
    "outgoing": ("inventory:delivery_list", "Delivery Orders"),
    "return": ("inventory:return_list", "Returns"),
    "internal": ("inventory:internal_transfer_list", "Internal Transfers"),
}


# ==========================================================
# PICKING LIST VIEWS
# ==========================================================

@login_required
def receipts_view(request):
    return get_pickings(request, "incoming")


@login_required
def deliveries_view(request):
    return get_pickings(request, "outgoing")


@login_required
def returns_view(request):
    return get_pickings(request, "return")


@login_required
def internal_transfers_view(request):
    return get_pickings(request, "internal")


# ==========================================================
# PICKINGS LIST
# ==========================================================

@login_required
def get_pickings(request, picking_type=None):

    # --------------------------------------------------
    # VIEW PERMISSION
    # --------------------------------------------------

    if not has_company_permission(
        request.user,
        request.company,
        "inventory.view_stockpicking",
    ):
        raise PermissionDenied(
            "You do not have permission to view inventory operations."
        )

    # --------------------------------------------------
    # COMPANY-SCOPED PICKINGS
    # --------------------------------------------------

    pickings = (
        StockPicking.objects
        .filter(company=request.company)
        .select_related(
            "picking_type",
            "partner",
            "sales_order",
            "purchase_order",
        )
        .prefetch_related("backorders")
    )




    # --------------------------------------------------
    # PICKING TYPE
    # --------------------------------------------------

    code = PICKING_TYPE_MAPPING.get(picking_type)

    if code:
        pickings = pickings.filter(
            picking_type__code=code
        )

    # --------------------------------------------------
    # SEARCH
    # --------------------------------------------------

    search_pickings = request.GET.get("search_pickings")

    if search_pickings:
        pickings = pickings.filter(
            Q(name__icontains=search_pickings)
            | Q(partner__name__icontains=search_pickings)
            | Q(sales_order__order_number__icontains=search_pickings)
            | Q(purchase_order__reference__icontains=search_pickings)
        )

    # --------------------------------------------------
    # STATUS FILTER
    # --------------------------------------------------

    picking_status = request.GET.get("picking_status")

    if picking_status:
        pickings = pickings.filter(
            status=picking_status
        )

    # --------------------------------------------------
        # RETURN DIRECTION
    # --------------------------------------------------
    return_direction = request.GET.get("return_direction")

    if return_direction == "customer":
        # Customer -> Internal
        pickings = pickings.filter(
            source_location__usage=StockLocation.Usage.CUSTOMER,
            dest_location__usage=StockLocation.Usage.INTERNAL,
        )

    elif return_direction == "vendor":
        # Internal -> Supplier
        pickings = pickings.filter(
            source_location__usage=StockLocation.Usage.INTERNAL,
            dest_location__usage=StockLocation.Usage.SUPPLIER,
        )

    # --------------------------------------------------
    # ORIGIN FILTER
    # --------------------------------------------------

    picking_origin = request.GET.get("picking_origin")

    if picking_origin:
        pickings = pickings.filter(
            Q(purchase_order__reference__icontains=picking_origin)
            | Q(sales_order__order_number__icontains=picking_origin)
        )

    # --------------------------------------------------
    # DATE FILTER
    # --------------------------------------------------

    today = timezone.localdate()

    preset = request.GET.get("preset")
    target_date = request.GET.get("target_date")

    parsed_target = None

    if target_date:
        try:
            parsed_target = date.fromisoformat(target_date)
        except ValueError:
            logger.warning(
                "Invalid picking target date: %s",
                target_date,
            )

    if parsed_target:

        pickings = pickings.filter(
            created_at__date=parsed_target
        )

    elif preset == "Today":

        pickings = pickings.filter(
            created_at__date=today
        )

    elif preset == "ThisWeek":

        week_start = today - timedelta(
            days=today.weekday()
        )

        pickings = pickings.filter(
            created_at__date__gte=week_start,
            created_at__date__lte=today,
        )

    elif preset == "ThisMonth":

        pickings = pickings.filter(
            created_at__year=today.year,
            created_at__month=today.month,
        )

    elif preset == "ThisYear":

        pickings = pickings.filter(
            created_at__year=today.year
        )

    # --------------------------------------------------
    # ORDERING
    # --------------------------------------------------

    pickings = pickings.order_by(
        "-created_at",
        "-id",
    )

    # --------------------------------------------------
    # CONTEXT
    # --------------------------------------------------

    context = _build_context(
        request,
        pickings,
        picking_type,
    )

    context.update({
        "permissions": _inventory_permissions(request),
    })

    # --------------------------------------------------
    # RESPONSE
    # --------------------------------------------------

    template = resolve_template(
        request,
        search_template="inventory/pickings/partials/pickings_table.html",
        partial_template="inventory/pickings/partials/pickings_partial.html",
        main_template= "inventory/pickings/pickings.html",

    )

    return render(request, template, context)



# ==========================================================
# CONTEXT BUILDER
# ==========================================================

def _build_context(request, pickings, picking_type):

    # --------------------------------------------------
    # FILTER URL
    # --------------------------------------------------

    url_config = PICKING_LIST_URLS.get(picking_type)

    filter_url = ""

    if url_config:

        url_name, _label = url_config

        try:
            filter_url = reverse(url_name)

        except NoReverseMatch:
            logger.exception(
                "Could not resolve inventory URL: %s",
                url_name,
            )

    # --------------------------------------------------
    # SUMMARY
    # --------------------------------------------------

    S = StockPicking.Status

    open_states = [
        S.DRAFT,
        S.WAITING,
        S.CONFIRMED,
        S.ASSIGNED,
    ]

    summary = pickings.aggregate(
        total_count=Count("id"),

        pending_count=Count(
            "id",
            filter=Q(status__in=open_states),
        ),

        completed_count=Count(
            "id",
            filter=Q(status=S.COMPLETED),
        ),

        cancelled_count=Count(
            "id",
            filter=Q(status=S.CANCELLED),
        ),

        backorder_count=Count("backorders", distinct=True)

    )



    # --------------------------------------------------
    # PAGINATION
    # --------------------------------------------------

    paginator = Paginator(
        pickings,
        10,
    )

    page_obj = paginator.get_page(
        request.GET.get("page")
    )

    return {
        "pickings": page_obj,
        "summary": summary,
        "picking_type": picking_type,
        "filter_url": filter_url,
    }
