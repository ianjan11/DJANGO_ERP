from decimal import Decimal
from django.utils import timezone
from inventory.models import StockLocation, StockMove


def _progress(order, line_field, out_field, back_field, usage):
    """'full', 'partial', 'none', 'cancelled', or None if nothing is stockable."""
    S = StockMove.Status
    lines = [l for l in order.lines.select_related("product") if l.product.is_stockable]
    if not lines:
        return None
    moves = list(StockMove.objects.filter(**{f"{line_field}__in": lines})
                 .select_related("product__uom", "product_uom",
                                 "source_location", "dest_location"))
    forward = [m for m in moves if getattr(m, out_field).usage == usage]
    if forward and all(m.status == S.CANCELLED for m in forward):
        return "cancelled"

    done = {l.pk: Decimal("0") for l in lines}
    for m in moves:
        line_id = getattr(m, f"{line_field}_id")
        if m.status != S.COMPLETED or line_id not in done:
            continue
        if getattr(m, out_field).usage == usage:
            done[line_id] += m.quantity_in_storage_uom
        elif getattr(m, back_field).usage == usage:      # return
            done[line_id] -= m.quantity_in_storage_uom

    def is_full(line):
        uom = getattr(line, "product_uom", None) or line.product.uom
        ordered = uom.convert_to(Decimal(str(line.quantity)), line.product.uom)
        return ordered - done[line.pk] < line.product.uom.rounding

    if all(is_full(l) for l in lines):
        return "full"
    return "partial" if any(q > 0 for q in done.values()) else "none"


def sync_order_status(picking):
    U = StockLocation.Usage
    so, po = picking.sales_order, picking.purchase_order

    if so:
        result = _progress(so, "sale_line", "dest_location", "source_location", U.CUSTOMER)
        if result:
            so.delivery_status = {"full": "DELIVERED", "partial": "PARTIALLY_DELIVERED",
                                  "none": "NOT_DELIVERED", "cancelled": "CANCELLED"}[result]
            so.delivered_at = (so.delivered_at or timezone.now()) if result == "full" else None
            so.save(update_fields=["delivery_status", "delivered_at", "updated_at"])

    if po:
        result = _progress(po, "purchase_line", "source_location", "dest_location", U.SUPPLIER)
        if result:
            po.shipment_status = {"full": "RECEIVED", "partial": "PARTIALLY_RECEIVED",
                                  "none": "NOT_RECEIVED", "cancelled": "CANCELLED"}[result]
            po.save(update_fields=["shipment_status", "updated_at"])

    # Deliveries, receipts and returns change what is left to invoice.
    from core.services.order_invoice_status import refresh_invoice_status
    for order in (so, po):
        if order:
            refresh_invoice_status(order)