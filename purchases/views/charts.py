
from collections import defaultdict
from datetime import datetime, time
from decimal import Decimal

from dateutil.relativedelta import relativedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Sum, Count, Q
from django.db.models.functions import TruncMonth
from django.http import JsonResponse
from django.utils import timezone

from core.utils.company_roles import has_company_permission
from purchases.utils.permissions import require_purchase_permission

from inventory.models import (
    StockLocation,
    StockMove,
    StockMoveLine,
)
from purchases.models import PurchaseOrder


def _aware(d):
    """Date -> timezone-aware datetime at 00:00."""
    return timezone.make_aware(datetime.combine(d, time.min))


@login_required
def purchases_view_charts(request):

    # ---------------------------------------------------------
    # PERMISSIONS
    # ---------------------------------------------------------

    require_purchase_permission(
        request,
        "purchases.view_purchaseorder",
    )

    company = request.company

    can_view_all_purchase_orders = has_company_permission(
        request.user,
        company,
        "purchases.can_view_all_purchase_orders",
    )

    today = timezone.localdate()

    SUPPLIER = StockLocation.Usage.SUPPLIER
    INTERNAL = StockLocation.Usage.INTERNAL

    # ---------------------------------------------------------
    # DATE RANGE: LAST 12 MONTHS
    # ---------------------------------------------------------

    current_month = today.replace(day=1)
    start_month = current_month - relativedelta(months=11)
    end_month = current_month + relativedelta(months=1)

    start_dt = _aware(start_month)
    end_dt = _aware(end_month)

    months = [
        start_month + relativedelta(months=i)
        for i in range(12)
    ]

    month_labels = [
        month.strftime("%b %Y")
        for month in months
    ]

    def _key(dt):
        if timezone.is_aware(dt):
            return timezone.localtime(dt).strftime("%Y-%m")

        return dt.strftime("%Y-%m")

    # ---------------------------------------------------------
    # BASE PURCHASE ORDERS
    # COMPANY + RECORD-LEVEL ACCESS
    # ---------------------------------------------------------

    purchase_orders = PurchaseOrder.objects.filter(
        company=company,
        created_at__gte=start_dt,
        created_at__lt=end_dt,
    )

    # Ordinary users see only their own purchase orders.
    if not can_view_all_purchase_orders:
        purchase_orders = purchase_orders.filter(
            created_by=request.user,
        )

    # Confirmed or Done purchase orders.
    confirmed_purchase_orders = purchase_orders.filter(
        status__in=["PURCHASE", "DONE"],
    )

    # ---------------------------------------------------------
    # LINE CHART 1: MONTHLY PURCHASE SPEND
    # ---------------------------------------------------------

    monthly_spend = (
        confirmed_purchase_orders
        .annotate(month=TruncMonth("created_at"))
        .values("month")
        .annotate(total=Sum("amount_total"))
        .order_by("month")
    )

    spend_map = {
        _key(row["month"]): row["total"] or Decimal("0")
        for row in monthly_spend
    }

    line_chart = {
        "labels": month_labels,
        "data": [
            float(
                spend_map.get(
                    month.strftime("%Y-%m"),
                    Decimal("0"),
                )
            )
            for month in months
        ],
    }

    # ---------------------------------------------------------
    # LINE CHART 2: MONTHLY PURCHASE ORDER VOLUME
    # ---------------------------------------------------------

    monthly_volume = (
        confirmed_purchase_orders
        .annotate(month=TruncMonth("created_at"))
        .values("month")
        .annotate(total=Count("id"))
        .order_by("month")
    )

    volume_map = {
        _key(row["month"]): row["total"] or 0
        for row in monthly_volume
    }

    volume_line_chart = {
        "labels": month_labels,
        "data": [
            volume_map.get(
                month.strftime("%Y-%m"),
                0,
            )
            for month in months
        ],
    }

    # ---------------------------------------------------------
    # PRODUCT MOVEMENTS
    #
    # Only completed incoming movements:
    # SUPPLIER -> INTERNAL
    #
    # A movement must be connected to a purchase order through:
    # StockMove.purchase_line
    # StockMove.picking.purchase_order
    #
    # Movement dates determine the chart period.
    # ---------------------------------------------------------

    movement_lines = StockMoveLine.objects.filter(
        move__company=company,
        move__product__company=company,
        move__purchase_line__isnull=False,
        move__picking__purchase_order__company=company,
        move__status=StockMove.Status.COMPLETED,
        created_at__gte=start_dt,
        created_at__lt=end_dt,
        source_location__usage=SUPPLIER,
        dest_location__usage=INTERNAL,
    )

    # Ordinary users see movements from their own purchase orders only.
    if not can_view_all_purchase_orders:
        movement_lines = movement_lines.filter(
            move__picking__purchase_order__created_by=request.user,
        )

    incoming_lines = movement_lines

    # ---------------------------------------------------------
    # TOP 5 PURCHASED PRODUCTS OVER THE LAST 12 MONTHS
    # ---------------------------------------------------------

    top_products = (
        incoming_lines
        .values(
            "move__product_id",
            "move__product__name",
        )
        .annotate(total_quantity=Sum("quantity"))
        .order_by("-total_quantity")[:5]
    )

    top_product_ids = [
        row["move__product_id"]
        for row in top_products
    ]

    product_names = {
        row["move__product_id"]: row["move__product__name"]
        for row in top_products
    }

    # ---------------------------------------------------------
    # MONTHLY DATA FOR TOP 5 PRODUCTS
    # ---------------------------------------------------------

    product_monthly_data = (
        incoming_lines
        .filter(
            move__product_id__in=top_product_ids,
        )
        .annotate(month=TruncMonth("created_at"))
        .values(
            "move__product_id",
            "month",
        )
        .annotate(total=Sum("quantity"))
        .order_by("month")
    )

    product_data_map = defaultdict(dict)

    for row in product_monthly_data:
        product_id = row["move__product_id"]

        product_data_map[product_id][_key(row["month"])] = (
            row["total"] or Decimal("0")
        )

    apex_series = [
        {
            "name": product_names[product_id],
            "data": [
                float(
                    product_data_map.get(product_id, {}).get(
                        month.strftime("%Y-%m"),
                        Decimal("0"),
                    )
                )
                for month in months
            ],
        }
        for product_id in top_product_ids
    ]

    apex_top_products = {
        "months": month_labels,
        "series": apex_series,
    }

    # ---------------------------------------------------------
    # BEST / LEAST PURCHASED: CURRENT MONTH
    # ---------------------------------------------------------

    this_month_incoming = incoming_lines.filter(
        created_at__gte=_aware(current_month),
        created_at__lt=end_dt,
    )

    this_month_purchases = list(
        this_month_incoming
        .values(
            "move__product_id",
            "move__product__name",
        )
        .annotate(total=Sum("quantity"))
        .order_by("-total")
    )

    def _ranking(rows):
        return {
            "labels": [
                row["move__product__name"]
                for row in rows
            ],
            "data": [
                float(row["total"] or 0)
                for row in rows
            ],
        }

    best_selling = _ranking(
        this_month_purchases[:5]
    )

    least_selling = _ranking(
        sorted(
            this_month_purchases,
            key=lambda row: row["total"] or 0,
        )[:5]
    )

    # ---------------------------------------------------------
    # TOP VENDORS BY SPEND
    # Uses permission-filtered purchase orders.
    # ---------------------------------------------------------

    top_vendors_query = list(
        confirmed_purchase_orders
        .values("partner__name")
        .annotate(total=Sum("amount_total"))
        .order_by("-total")[:5]
    )

    top_vendors = {
        "labels": [
            row["partner__name"] or "Unknown Vendor"
            for row in top_vendors_query
        ],
        "data": [
            float(row["total"] or 0)
            for row in top_vendors_query
        ],
    }

    # ---------------------------------------------------------
    # DONUT CHART: RFQ STATUS
    # ---------------------------------------------------------

    def get_rfq_status():

        counts = purchase_orders.aggregate(
            draft=Count(
                "id",
                filter=Q(status="DRAFT"),
            ),
            sent=Count(
                "id",
                filter=Q(status="SENT"),
            ),
            to_approve=Count(
                "id",
                filter=Q(status="TO_APPROVE"),
            ),
            purchase=Count(
                "id",
                filter=Q(status="PURCHASE"),
            ),
            cancelled=Count(
                "id",
                filter=Q(status="CANCELLED"),
            ),
        )

        return {
            "labels": [
                "RFQ",
                "RFQ Sent",
                "To Approve",
                "Purchase Order",
                "Cancelled",
            ],
            "series": [
                counts["draft"],
                counts["sent"],
                counts["to_approve"],
                counts["purchase"],
                counts["cancelled"],
            ],
        }

    # ---------------------------------------------------------
    # DONUT CHART: PURCHASE ORDER STATUS
    # ---------------------------------------------------------

    def get_purchase_order_status():

        counts = purchase_orders.aggregate(
            purchase=Count(
                "id",
                filter=Q(status="PURCHASE"),
            ),
            done=Count(
                "id",
                filter=Q(status="DONE"),
            ),
            cancelled=Count(
                "id",
                filter=Q(status="CANCELLED"),
            ),
        )

        return {
            "labels": [
                "Purchase Order",
                "Locked / Done",
                "Cancelled",
            ],
            "series": [
                counts["purchase"],
                counts["done"],
                counts["cancelled"],
            ],
        }

    # ---------------------------------------------------------
    # DONUT CHART: RECEIPT STATUS
    # ---------------------------------------------------------

    def get_receipt_status_donut():

        counts = purchase_orders.aggregate(
            not_received=Count(
                "id",
                filter=Q(shipment_status="NOT_RECEIVED"),
            ),
            partial=Count(
                "id",
                filter=Q(shipment_status="PARTIALLY_RECEIVED"),
            ),
            received=Count(
                "id",
                filter=Q(shipment_status="RECEIVED"),
            ),
            cancelled=Count(
                "id",
                filter=Q(shipment_status="CANCELLED"),
            ),
        )

        return {
            "labels": [
                "Not Received",
                "Partially Received",
                "Received",
                "Cancelled",
            ],
            "series": [
                counts["not_received"],
                counts["partial"],
                counts["received"],
                counts["cancelled"],
            ],
        }

    # ---------------------------------------------------------
    # DONUT CHART: PURCHASE INVOICE STATUS
    # ---------------------------------------------------------

    def get_purchase_invoice_status_donut():

        counts = purchase_orders.aggregate(
            no=Count(
                "id",
                filter=Q(invoice_status="no"),
            ),
            to_invoice=Count(
                "id",
                filter=Q(invoice_status="to_invoice"),
            ),
            invoiced=Count(
                "id",
                filter=Q(invoice_status="invoiced"),
            ),
        )

        return {
            "labels": [
                "Nothing to Bill",
                "To Bill",
                "Fully Billed",
            ],
            "series": [
                counts["no"],
                counts["to_invoice"],
                counts["invoiced"],
            ],
        }

    # ---------------------------------------------------------
    # RESPONSE
    # ---------------------------------------------------------

    return JsonResponse({
        "line_chart": line_chart,
        "volume_line_chart": volume_line_chart,
        "apex_top_products": apex_top_products,
        "best_selling": best_selling,
        "least_selling": least_selling,
        "top_vendors": top_vendors,
        "pie_quotations": get_rfq_status(),
        "pie_purchases": get_purchase_order_status(),
        "pie_receipt": get_receipt_status_donut(),
        "pie_invoices": get_purchase_invoice_status_donut(),
    })
