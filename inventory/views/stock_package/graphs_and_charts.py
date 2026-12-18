
import logging
from collections import defaultdict
from datetime import datetime, time
from decimal import Decimal

from dateutil.relativedelta import relativedelta

from django.contrib.auth.decorators import login_required
from django.db.models import (
    Sum,
    F,
    Value,
    Case,
    When,
    DecimalField,
    ExpressionWrapper,
)
from django.db.models.functions import TruncMonth, Coalesce
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from accounting.models import AccountMove, AccountMoveLine

from inventory.models import (
    StockLocation,
    StockMove,
    StockMoveLine,
)

from inventory.services.stock.load_product import load_product
from inventory.utils.permissions import require_inventory_permission


logger = logging.getLogger(__name__)

ZERO = Decimal("0")
DECIMAL_FIELD = DecimalField(max_digits=24, decimal_places=6)


def _aware(d):
    """Convert a date to a timezone-aware datetime at midnight."""
    return timezone.make_aware(
        datetime.combine(d, time.min)
    )


def _month_key(value):
    if isinstance(value, datetime) and timezone.is_aware(value):
        value = timezone.localtime(value)

    return value.strftime("%Y-%m")


# ---------------------------------------------------------------------------
# PRODUCT INFORMATION
# ---------------------------------------------------------------------------

@login_required
@require_GET
def product_info_view(request, product_id):
    require_inventory_permission(
        request,
        "inventory.view_product",
    )

    product = load_product(
        product_id=product_id,
        request=request,
    )

    context = {
        "product": product,
        "back_url": reverse(
            "inventory:stock_detail",
            args=[product_id],
        ),
    }

    if request.headers.get("HX-Request"):
        return render(
            request,
            "inventory/stock/partials/product_info_partial.html",
            context,
        )

    return render(
        request,
        "inventory/stock/product_info.html",
        context,
    )


# ---------------------------------------------------------------------------
# PRODUCT CHARTS
# ---------------------------------------------------------------------------

@login_required
@require_GET
def product_view_charts(request, product_id):
    require_inventory_permission(
        request,
        "inventory.view_product",
    )

    require_inventory_permission(
        request,
        "inventory.view_stockmove",
    )

    company = request.company
    today = timezone.localdate()

    product = load_product(
        product_id=product_id,
        request=request,
    )

    if not product:
        return JsonResponse(
            {"error": "Product not found."},
            status=404,
        )

    # ---------------------------------------------------------
    # DATE RANGE: LAST 12 MONTHS, INCLUDING CURRENT MONTH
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

    labels = [
        month.strftime("%b %Y")
        for month in months
    ]

    month_keys = [
        month.strftime("%Y-%m")
        for month in months
    ]

    # ---------------------------------------------------------
    # INITIALISE MONTHLY DATA
    # ---------------------------------------------------------
    sales_qty = defaultdict(lambda: ZERO)
    sales_revenue = defaultdict(lambda: ZERO)
    customer_returns = defaultdict(lambda: ZERO)
    supplier_receipts = defaultdict(lambda: ZERO)
    supplier_returns = defaultdict(lambda: ZERO)
    deliveries = defaultdict(lambda: ZERO)

    # ---------------------------------------------------------
    # 1. SALES AND REVENUE
    #
    # Source: POSTED customer invoices and credit notes.
    # Revenue is net of line discounts and converted to
    # company currency using the invoice's saved exchange rate.
    # ---------------------------------------------------------
    discounted_line_total = ExpressionWrapper(
        F("quantity")
        * F("price_unit")
        * (
            Value(Decimal("1"))
            - F("discount_percent") / Value(Decimal("100"))
        ),
        output_field=DECIMAL_FIELD,
    )

    company_currency_total = ExpressionWrapper(
        discounted_line_total
        * Coalesce(
            F("move__currency_rate"),
            Value(Decimal("1")),
        ),
        output_field=DECIMAL_FIELD,
    )

    invoice_lines = (
        AccountMoveLine.objects
        .filter(
            move__company=company,
            move__state=AccountMove.State.POSTED,
            move__move_type__in=[
                AccountMove.MoveType.OUT_INVOICE,
                AccountMove.MoveType.OUT_REFUND,
            ],
            line_type=AccountMoveLine.LineType.PRODUCT,
            product=product,
            move__issue_date__gte=start_month,
            move__issue_date__lt=end_month,
        )
        .annotate(
            month=TruncMonth("move__issue_date"),
            signed_quantity=Case(
                When(
                    move__move_type=AccountMove.MoveType.OUT_REFUND,
                    then=-F("quantity"),
                ),
                default=F("quantity"),
                output_field=DECIMAL_FIELD,
            ),
            signed_revenue=Case(
                When(
                    move__move_type=AccountMove.MoveType.OUT_REFUND,
                    then=-company_currency_total,
                ),
                default=company_currency_total,
                output_field=DECIMAL_FIELD,
            ),
        )
        .values("month")
        .annotate(
            quantity=Sum("signed_quantity"),
            revenue=Sum("signed_revenue"),
        )
        .order_by("month")
    )

    for row in invoice_lines:
        key = _month_key(row["month"])

        sales_qty[key] = row["quantity"] or ZERO
        sales_revenue[key] = row["revenue"] or ZERO

    # ---------------------------------------------------------
    # 2. EXECUTED STOCK MOVEMENTS
    #
    # Use StockMove.completed_at, not StockMoveLine.created_at.
    # Convert quantities to the product storage UoM.
    # ---------------------------------------------------------
    movement_lines = (
        StockMoveLine.objects
        .filter(
            product=product,
            move__company=company,
            move__status=StockMove.Status.COMPLETED,
            move__completed_at__gte=start_dt,
            move__completed_at__lt=end_dt,
        )
        .select_related(
            "product",
            "product__uom",
            "product_uom",
            "move",
            "source_location",
            "dest_location",
        )
        .order_by("move__completed_at")
    )

    INTERNAL = StockLocation.Usage.INTERNAL
    CUSTOMER = StockLocation.Usage.CUSTOMER
    SUPPLIER = StockLocation.Usage.SUPPLIER

    for line in movement_lines.iterator(chunk_size=1000):
        completed_at = line.move.completed_at

        if not completed_at:
            continue

        key = _month_key(completed_at)
        quantity = line.quantity_in_storage_uom

        source = line.source_location.usage
        destination = line.dest_location.usage

        if source == SUPPLIER and destination == INTERNAL:
            supplier_receipts[key] += quantity

        elif source == INTERNAL and destination == CUSTOMER:
            deliveries[key] += quantity

        elif source == CUSTOMER and destination == INTERNAL:
            customer_returns[key] += quantity

        elif source == INTERNAL and destination == SUPPLIER:
            supplier_returns[key] += quantity

    # ---------------------------------------------------------
    # 3. CHART DATA
    # ---------------------------------------------------------
    def values_for(mapping):
        return [
            float(mapping.get(key, ZERO))
            for key in month_keys
        ]

    net_sales_quantity = {
        key: (
            deliveries.get(key, ZERO)
            - customer_returns.get(key, ZERO)
        )
        for key in month_keys
    }

    net_purchase_quantity = {
        key: (
            supplier_receipts.get(key, ZERO)
            - supplier_returns.get(key, ZERO)
        )
        for key in month_keys
    }

    # ---------------------------------------------------------
    # 4. CURRENT STOCK POSITION
    # ---------------------------------------------------------
    available_stock = product.available_stock()
    reserved_stock = product.reserved_stock()
    available_to_sale = product.available_to_sale

    # ---------------------------------------------------------
    # 5. JSON RESPONSE
    # ---------------------------------------------------------
    return JsonResponse({
        "product": {
            "id": product.pk,
            "name": product.name,
            "sku": product.sku,
            "uom": str(product.uom),
        },

        "period": {
            "labels": labels,
            "start": start_month.isoformat(),
            "end": (
                end_month - relativedelta(days=1)
            ).isoformat(),
        },

        "stock_summary": {
            "on_hand": float(available_stock or ZERO),
            "reserved": float(reserved_stock or ZERO),
            "available_to_sale": float(
                available_to_sale or ZERO
            ),
        },

        # Chart 1: Monthly invoiced sales and revenue
        "sales_chart": {
            "labels": labels,
            "quantity": values_for(sales_qty),
            "revenue": values_for(sales_revenue),
        },

        # Chart 2: Stock movement
        "stock_movement_chart": {
            "labels": labels,
            "receipts": values_for(supplier_receipts),
            "deliveries": values_for(deliveries),
            "customer_returns": values_for(customer_returns),
            "supplier_returns": values_for(supplier_returns),
        },

        # Chart 3: Net sales versus net purchases
        "sales_purchase_chart": {
            "labels": labels,
            "net_sales": values_for(net_sales_quantity),
            "net_purchases": values_for(net_purchase_quantity),
        },

        # Chart 4: Sales revenue trend
        "revenue_trend_chart": {
            "labels": labels,
            "data": values_for(sales_revenue),
        },
    })
