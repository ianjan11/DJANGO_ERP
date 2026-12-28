# core/services/order_invoice_status.py
"""Header invoice_status for sales and purchase orders, following Odoo's rules."""
from decimal import Decimal

from django.db import transaction

CONFIRMED_STATES = {"CONFIRMED", "PURCHASE"}


def invoice_status_from_lines(lines):
    """
    lines: iterable of (ordered, target, invoiced_incl_draft, rounding).
    target = delivered/received qty or ordered qty, depending on invoice policy.
    """
    lines = list(lines)
    # A negative difference also counts: a credit note is due.
    if any(abs(target - billed) >= rounding for _, target, billed, rounding in lines):
        return "to_invoice"
    if lines and all(ordered - billed < rounding for ordered, _, billed, rounding in lines):
        return "invoiced"
    return "no"


def _rounding(line):
    """Services may have no unit of measure."""
    uom = getattr(line, "product_uom", None) or line.product.uom
    return uom.rounding if uom else Decimal("0.01")


@transaction.atomic
def refresh_invoice_status(order):
    from accounting.services.invoice.to_invoice_service import (
        _drafted_quantity, invoice_target,
    )

    row = type(order).objects.select_for_update().get(pk=order.pk)

    status = "no"
    if row.status in CONFIRMED_STATES:
        status = invoice_status_from_lines(
            (
                Decimal(str(line.quantity)),
                Decimal(str(invoice_target(line))),
                line.qty_invoiced + _drafted_quantity(line),
                _rounding(line),
            )
            for line in row.lines.select_related("product__uom")
        )

    if row.invoice_status != status:
        row.invoice_status = status
        row.save(update_fields=["invoice_status", "updated_at"])

    order.invoice_status = status
    return status