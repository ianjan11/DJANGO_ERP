import logging
from datetime import date, datetime
from decimal import Decimal

from django.db.models import Sum

from inventory.models import (
    StockLocation,
    StockMove,
    StockPicking,
    StockPickingType,
)
from purchases.models import PurchaseOrderLine

logger = logging.getLogger("sales.invoice")

ZERO = Decimal("0")


class StockPickingValidationService:
    """
    Validation engine for StockPicking transfers and demand lines (StockMove):
    header integrity, structural line rules, and return bounds.

    Stock availability is deliberately NOT validated (Odoo-style permissive
    inventory). A picking can demand more than is on hand; shortages surface
    through reservation state (CONFIRMED / PARTIALLY_AVAILABLE) and, at
    completion, as negative quants, never as a document-editing error.

    Returns standard result dicts compatible with `_collect`:
        {
            "errors": {field: [msgs]},
            "warnings": {field: [msgs]},
            "row_errors": {index: {field: [msgs]}},
            "row_warnings": {index: {field: [msgs]}},
        }
    """


    # =====================================================
    # PUBLIC ENTRY POINT
    # =====================================================

    def validate_picking(self, picking: StockPicking, lines=None) -> dict:
        """
        Validates picking header, structural line rules and return bounds.

        lines : Iterable of StockMove instances (unsaved formset lines or DB models).
        """
        lines = list(self._get_lines(picking) if lines is None else lines)

        errors: dict = {}
        warnings: dict = {}
        row_errors: dict = {}
        row_warnings: dict = {}

        # 1. Header Validation
        self._validate_header(picking, lines, errors, warnings)

        # 2. Line Validation (structure, over-receipt, returns)
        for idx, move in enumerate(lines):
            line_errs = self._validate_line(move, picking, lines)
            if line_errs:
                # Same key as the formset rows ("items-0"), so the UI can place the error.
                row_key = getattr(move, "row_key", None) or f"items-{idx}"
                row_errors[row_key] = line_errs

        return {
            "errors": errors,
            "warnings": warnings,
            "row_errors": row_errors,
            "row_warnings": row_warnings,
        }

    # =====================================================
    # 1. HEADER VALIDATION
    # =====================================================

    def _validate_header(self, picking: StockPicking, lines, errors, warnings):

        picking_type = getattr(picking, "picking_type", None)
        if picking_type is None:
            errors["picking_type"] = ["Operation type is required."]

        if picking_type and getattr(picking_type, "partner_required", False):
            if not getattr(picking, "partner_id", None):
                errors["partner"] = ["Partner is required for this operation type."]

        source = getattr(picking, "source_location", None)
        dest = getattr(picking, "dest_location", None)

        if not source:
            errors["source_location"] = ["Source location is required."]
        if not dest:
            errors["dest_location"] = ["Destination location is required."]

        if source and dest:
            if source.id == dest.id:
                errors["dest_location"] = ["Source and destination locations must differ."]
            if source.usage == StockLocation.Usage.VIEW:
                errors["source_location"] = [f"View location '{source.complete_name}' cannot be used as source."]
            if dest.usage == StockLocation.Usage.VIEW:
                errors["dest_location"] = [f"View location '{dest.complete_name}' cannot be used as destination."]

        scheduled = getattr(picking, "scheduled_date", None)
        if scheduled is not None and not isinstance(scheduled, (date, datetime)):
            errors["scheduled_date"] = ["Enter a valid scheduled date."]

    # =====================================================
    # 2. LINE VALIDATION
    # =====================================================

    def _validate_line(self, move: StockMove, picking: StockPicking, lines) -> dict:
        line_errors = {}

        product = getattr(move, "product", None)
        if product is None:
            line_errors["product"] = ["Product is required."]
            return line_errors

        if hasattr(product, "is_stockable") and not product.is_stockable:
            line_errors["product"] = [
                f"'{product.name}' is a "
                f"{product.get_product_type_display() if hasattr(product, 'get_product_type_display') else 'non-storable'}"
                " product and cannot appear in a stock move."
            ]

        qty = getattr(move, "quantity", None)
        if qty is None or qty <= ZERO:
            line_errors["quantity"] = ["Quantity must be greater than zero."]

        uom = getattr(move, "product_uom", None) or getattr(product, "uom", None)
        product_uom = getattr(product, "uom", None)
        if uom and product_uom and getattr(uom, "category_id", None) != getattr(product_uom, "category_id", None):
            line_errors["product_uom"] = [
                f"UoM '{uom.name}' is incompatible with product storage UoM '{product_uom.name}'."
            ]

        src = getattr(move, "source_location", None) or picking.source_location
        dst = getattr(move, "dest_location", None) or picking.dest_location

        if src and dst and src.id == dst.id:
            line_errors["dest_location"] = ["Source and destination locations must differ."]

        tracking = getattr(product, "tracking", "none")
        lot = getattr(move, "lot", None)

        if tracking in ("lot", "serial") and not lot:
            line_errors["lot"] = [f"Product '{product.name}' is tracked by {tracking}: a lot/serial number is required."]
        elif tracking == "none" and lot:
            line_errors["lot"] = [f"Product '{product.name}' is not tracked, so a lot/serial number cannot be assigned."]

        self._validate_over_receipt(move, picking, lines, line_errors)
        self._validate_return(move, picking, line_errors)

        return line_errors

    # =====================================================
    # 3. OVER-RECEIPT (INCOMING)
    # =====================================================

    def _validate_over_receipt(self, move, picking, lines, line_errors):
        """
        Block receipts that would exceed the PO line quantity.

            total = other vendor receipts (done + open, incl. backorders)
                    - completed returns to the vendor
                    + this picking's open rows for the same PO line

        All quantities are compared in the product's storage UoM.
        """
        Status = StockMove.Status
        Usage = StockLocation.Usage
        closed = (Status.COMPLETED, Status.CANCELLED)

        if getattr(picking.picking_type, "code", None) != StockPickingType.Code.INCOMING:
            return
        if not move.purchase_line_id or move.status in closed:
            return
        if "quantity" in line_errors or "product_uom" in line_errors:
            return  # the quantity cannot be converted or compared

        po_line = PurchaseOrderLine.objects.select_related("product__uom").get(pk=move.purchase_line_id)
        product = po_line.product

        if move.product_id != product.pk:
            line_errors["product"] = [
                f"This row belongs to a purchase order line for '{product.name}'; "
                "the product cannot be changed."
            ]
            return

        # Same UoM fallback as PurchaseOrder.confirm()
        order_uom = getattr(po_line, "product_uom", None) or product.uom
        ordered = order_uom.convert_to(Decimal(str(po_line.quantity)), product.uom)

        others = (
            StockMove.objects.filter(purchase_line_id=po_line.pk)
            .exclude(status=Status.CANCELLED)
            .select_related("product__uom", "product_uom", "source_location", "dest_location")
        )
        if picking.pk:
            others = others.exclude(picking_id=picking.pk, status__in=StockMove.OPEN_STATUSES)

        total = ZERO
        for m in others:
            # Only the vendor step counts, so internal steps are not counted twice.
            if m.source_location.usage == Usage.SUPPLIER:
                total += m.quantity_in_storage_uom
            elif m.dest_location.usage == Usage.SUPPLIER and m.status == Status.COMPLETED:
                total -= m.quantity_in_storage_uom

        for m in lines:
            if m.purchase_line_id != po_line.pk or m.status in closed or m.product_id != product.pk:
                continue
            uom = m.product_uom or product.uom
            if uom.category_id == product.uom.category_id and (m.quantity or ZERO) > ZERO:
                total += uom.convert_to(m.quantity, product.uom)

        excess = total - ordered
        if excess < product.uom.rounding:  # ignore UoM conversion dust
            return

        line_errors["quantity"] = [
            f"Cannot receive more than ordered for '{product.name}': ordered "
            f"{self._fmt(ordered)} {product.uom}, total receipt would be {self._fmt(total)} "
            f"(+{self._fmt(excess)}). Put the extra on a new purchase order."
        ]

    # =====================================================
    # 4. RETURN VALIDATION
    # =====================================================

    def _validate_return(self, move, picking, line_errors):
        """Validates return bounds against completed quantities on linked lines."""
        if getattr(picking.picking_type, "code", None) != StockPickingType.Code.RETURN:
            return

        qty = getattr(move, "quantity", ZERO) or ZERO
        if qty <= ZERO:
            return

        if move.sale_line_id:
            link = {"sale_line_id": move.sale_line_id}
            origin_ref = f"Sales Line #{move.sale_line_id}"
        elif move.purchase_line_id:
            link = {"purchase_line_id": move.purchase_line_id}
            origin_ref = f"Purchase Line #{move.purchase_line_id}"
        else:
            return

        max_returnable = StockMove.objects.filter(
            status=StockMove.Status.COMPLETED, **link
        ).aggregate(total=Sum("quantity"))["total"] or ZERO

        if qty > max_returnable:
            line_errors.setdefault("quantity", []).append(
                f"Return quantity ({qty}) exceeds total completed quantity ({max_returnable}) for {origin_ref}."
            )

    # =====================================================
    # HELPERS
    # =====================================================

    @staticmethod
    def _fmt(qty):
        return f"{qty.quantize(Decimal('0.000001')).normalize():f}"

    @staticmethod
    def _get_lines(picking: StockPicking):
        return (
            StockMove.objects.filter(picking=picking)
            .select_related("product__uom", "product_uom")
            .order_by("id")
        )