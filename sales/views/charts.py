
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
from sales.utils.permissions import require_sales_permission

from inventory.models import (
    StockLocation,
    StockMove,
    StockMoveLine,
)
from sales.models import SalesOrder


def _aware(d):
    """Date -> timezone-aware datetime at 00:00."""
    return timezone.make_aware(datetime.combine(d, time.min))


@login_required
def sales_view_charts(request):

    # ---------------------------------------------------------
    # PERMISSIONS
    # ---------------------------------------------------------
    require_sales_permission(request, "sales.view_salesorder")

    company = request.company

    can_view_all_sales_orders = has_company_permission(
        request.user,
        company,
        "sales.can_view_all_sales_orders",
    )

    today = timezone.localdate()

    INTERNAL = StockLocation.Usage.INTERNAL
    CUSTOMER = StockLocation.Usage.CUSTOMER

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
    # BASE SALES ORDERS
    # COMPANY + RECORD-LEVEL ACCESS
    # ---------------------------------------------------------
    sales_orders = SalesOrder.objects.filter(
        company=company,
        created_at__gte=start_dt,
        created_at__lt=end_dt,
    )

    # Ordinary users see only their own orders.
    if not can_view_all_sales_orders:
        sales_orders = sales_orders.filter(
            created_by=request.user,
        )

    # Confirmed or Done orders.
    confirmed_sales_orders = sales_orders.filter(
        status__in=["CONFIRMED", "DONE"]
    )

    # ---------------------------------------------------------
    # LINE CHART 1: MONTHLY SALES REVENUE
    # ---------------------------------------------------------
    monthly_revenue = (
        confirmed_sales_orders
        .annotate(month=TruncMonth("created_at"))
        .values("month")
        .annotate(total=Sum("amount_total"))
        .order_by("month")
    )

    revenue_map = {
        _key(row["month"]): row["total"] or Decimal("0")
        for row in monthly_revenue
    }

    line_chart = {
        "labels": month_labels,
        "data": [
            float(
                revenue_map.get(
                    month.strftime("%Y-%m"),
                    Decimal("0"),
                )
            )
            for month in months
        ],
    }

    # ---------------------------------------------------------
    # LINE CHART 2: MONTHLY SALES ORDER VOLUME
    # ---------------------------------------------------------
    monthly_volume = (
        confirmed_sales_orders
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
    # Only completed outgoing movements:
    # INTERNAL -> CUSTOMER
    #
    # A movement must be connected to a sales order through:
    # StockMove.sale_line
    # StockMove.picking.sales_order
    #
    # Movement dates determine the chart period.
    # ---------------------------------------------------------
    movement_lines = StockMoveLine.objects.filter(
        move__company=company,
        move__product__company=company,
        move__sale_line__isnull=False,
        move__picking__sales_order__company=company,
        move__status=StockMove.Status.COMPLETED,
        created_at__gte=start_dt,
        created_at__lt=end_dt,
        source_location__usage=INTERNAL,
        dest_location__usage=CUSTOMER,
    )

    # Ordinary users see movements from their own sales orders only.
    if not can_view_all_sales_orders:
        movement_lines = movement_lines.filter(
            move__picking__sales_order__created_by=request.user,
        )

    outgoing_lines = movement_lines

    # ---------------------------------------------------------
    # TOP 5 PRODUCTS OVER THE LAST 12 MONTHS
    # ---------------------------------------------------------
    top_products = (
        outgoing_lines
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
        outgoing_lines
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
    # BEST / LEAST SELLING: CURRENT MONTH
    # ---------------------------------------------------------
    this_month_outgoing = outgoing_lines.filter(
        created_at__gte=_aware(current_month),
        created_at__lt=end_dt,
    )

    this_month_sales = list(
        this_month_outgoing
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
        this_month_sales[:5]
    )

    least_selling = _ranking(
        sorted(
            this_month_sales,
            key=lambda row: row["total"] or 0,
        )[:5]
    )

    # ---------------------------------------------------------
    # TOP CUSTOMERS BY REVENUE
    # Uses permission-filtered sales orders.
    # ---------------------------------------------------------
    top_customers_query = list(
        confirmed_sales_orders
        .values("partner__name")
        .annotate(total=Sum("amount_total"))
        .order_by("-total")[:5]
    )

    top_customers = {
        "labels": [
            row["partner__name"] or "Unknown Partner"
            for row in top_customers_query
        ],
        "data": [
            float(row["total"] or 0)
            for row in top_customers_query
        ],
    }

    # ---------------------------------------------------------
    # DONUT CHART: QUOTATION STATUS
    # ---------------------------------------------------------
    def get_quotations_status():

        counts = sales_orders.aggregate(
            draft=Count(
                "id",
                filter=Q(status="DRAFT"),
            ),
            sent=Count(
                "id",
                filter=Q(status="SENT"),
            ),
            confirmed=Count(
                "id",
                filter=Q(status="CONFIRMED"),
            ),
            cancelled=Count(
                "id",
                filter=Q(status="CANCELLED"),
            ),
        )

        return {
            "labels": [
                "Quotation",
                "Quotation Sent",
                "Confirmed",
                "Cancelled",
            ],
            "series": [
                counts["draft"],
                counts["sent"],
                counts["confirmed"],
                counts["cancelled"],
            ],
        }

    # ---------------------------------------------------------
    # DONUT CHART: SALES ORDER STATUS
    # ---------------------------------------------------------
    def get_sales_order_status():

        counts = sales_orders.aggregate(
            confirmed=Count(
                "id",
                filter=Q(status="CONFIRMED"),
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
                "Sales Order",
                "Locked / Done",
                "Cancelled",
            ],
            "series": [
                counts["confirmed"],
                counts["done"],
                counts["cancelled"],
            ],
        }

    # ---------------------------------------------------------
    # DONUT CHART: DELIVERY STATUS
    # ---------------------------------------------------------
    def get_delivery_status_donut():

        counts = sales_orders.aggregate(
            not_delivered=Count(
                "id",
                filter=Q(delivery_status="NOT_DELIVERED"),
            ),
            partial=Count(
                "id",
                filter=Q(delivery_status="PARTIALLY_DELIVERED"),
            ),
            delivered=Count(
                "id",
                filter=Q(delivery_status="DELIVERED"),
            ),
            cancelled=Count(
                "id",
                filter=Q(delivery_status="CANCELLED"),
            ),
        )

        return {
            "labels": [
                "Not Delivered",
                "Partially Delivered",
                "Delivered",
                "Cancelled",
            ],
            "series": [
                counts["not_delivered"],
                counts["partial"],
                counts["delivered"],
                counts["cancelled"],
            ],
        }

    # ---------------------------------------------------------
    # DONUT CHART: INVOICE STATUS
    # ---------------------------------------------------------
    def get_invoice_status_donut():

        counts = sales_orders.aggregate(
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
                "Nothing to Invoice",
                "To Invoice",
                "Fully Invoiced",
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
        "top_customers": top_customers,
        "pie_quotations": get_quotations_status(),
        "pie_sales": get_sales_order_status(),
        "pie_delivery": get_delivery_status_donut(),
        "pie_invoices": get_invoice_status_donut(),
    })
