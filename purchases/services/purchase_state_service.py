from accounting.models import AccountMove
from core.utils.result import ok, fail
from inventory.models import StockPicking

class PurchaseOrdersStateService:
    """
    Controls purchase order workflow state and transitions.

    Responsibilities:
    - state transitions
    - workflow locks
    - edit permissions
    - send/approval guards
    - cancellation rules
    - reset-to-draft rules

    Does NOT:
    - update database rows
    - calculate totals
    - calculate stock
    - cancel shipments
    - create/reverse accounting moves
    - render templates
    """

    # =========================================================
    # WORKFLOW STATES
    # =========================================================

    DRAFT = "DRAFT"
    SENT = "SENT"
    TO_APPROVE = "TO_APPROVE"
    PURCHASE = "PURCHASE"
    DONE = "DONE"
    CANCELLED = "CANCELLED"

    STATUS_CHOICES = (
        (DRAFT, "RFQ"),
        (SENT, "RFQ Sent"),
        (TO_APPROVE, "To Approve"),
        (PURCHASE, "Purchase Order"),
        (DONE, "Locked/Done"),
        (CANCELLED, "Cancelled"),
    )

    ALLOWED_TRANSITIONS = {
        DRAFT: [SENT, TO_APPROVE, PURCHASE, CANCELLED],
        SENT: [TO_APPROVE, PURCHASE, CANCELLED, DRAFT],
        TO_APPROVE: [PURCHASE, CANCELLED, DRAFT],
        PURCHASE: [DONE, CANCELLED, DRAFT],
        DONE: [],
        CANCELLED: [],
    }

    PAYMENT_LOCKED_STATES = ("partial", "paid")
    ORDER_ORIGIN = "purchase_order"

    # =========================================================
    # INTERNAL QUERIES
    # =========================================================

    def _has_receipt_progress(self, order):
        """True if any non-cancelled receipt has physically completed."""
        return (
            order.pickings
            .exclude(status=StockPicking.Status.CANCELLED)
            .filter(status=StockPicking.Status.COMPLETED)
            .exists()
        )

    def _has_active_bill(self, order):
        """True if the order has any vendor bill that is not cancelled."""
        return (
            AccountMove.objects
            .filter(
                origin_type=self.ORDER_ORIGIN,
                origin_id=order.pk,
            )
            .exclude(state=AccountMove.State.CANCELLED)
            .exists()
        )

    def _has_payment_allocation(self, order):
        return getattr(order, "payment_state", None) in self.PAYMENT_LOCKED_STATES

    def _validate_vendor_and_lines(self, order):
        errors = {}

        if not order.partner_id:
            errors["partner"] = ["Purchase Order requires a vendor."]
        if not order.lines.exists():
            errors["lines"] = ["Purchase Order requires at least one line item."]

        return fail(errors=errors) if errors else ok()

    # =========================================================
    # STATE CHECKS
    # =========================================================

    def can_transition(self, current_state, new_state):
        """Check whether a workflow transition is allowed."""
        return new_state in self.ALLOWED_TRANSITIONS.get(current_state, [])

    def is_editable(self, order):
        """Only DRAFT purchase orders are directly editable."""
        return order.status == self.DRAFT

    def can_delete(self, order):
        """Only DRAFT orders may be hard-deleted."""
        return order.status == self.DRAFT

    # =========================================================
    # TRANSITION VALIDATION
    # =========================================================

    def can_send(self, order):
        """Validate DRAFT -> SENT."""
        errors = {}

        if not order.partner_id:
            errors["partner"] = [
                "RFQ requires a vendor before it can be sent."
            ]
        if not order.lines.exists():
            errors["lines"] = [
                "RFQ requires at least one line item before it can be sent."
            ]

        return fail(errors=errors) if errors else ok()

    def can_request_approval(self, order):
        """Validate DRAFT/SENT -> TO_APPROVE."""
        return self._validate_vendor_and_lines(order)

    def can_confirm(self, order):
        """Validate DRAFT/SENT/TO_APPROVE -> PURCHASE."""
        return self._validate_vendor_and_lines(order)

    def can_mark_done(self, order):
        """Validate PURCHASE -> DONE (permanently locks the order)."""
        errors = {}

        if getattr(order, "amount_residual", 0) > 0:
            errors["payment"] = [
                "Purchase Order still has an outstanding balance."
            ]

        return fail(errors=errors) if errors else ok()

    def can_cancel(self, order):
        """
        Validate cancelling a purchase order.

        Blocked by: DONE status, completed receipts (use returns
        instead), payment allocations and non-cancelled vendor bills.
        """
        errors = {}

        if order.status == self.DONE:
            errors["status"] = [
                "Locked/Done purchase orders cannot be cancelled."
            ]

        if self._has_receipt_progress(order):
            errors["receipt"] = [
                "Purchase order has received goods and cannot be "
                "cancelled. Process the received goods through returns "
                "instead."
            ]

        if self._has_payment_allocation(order):
            errors["payment"] = [
                "Purchase order has payment allocations and cannot be "
                "cancelled. Remove the payment allocation first."
            ]

        if self._has_active_bill(order):
            errors["invoice"] = [
                "Purchase order has vendor bill progress and cannot be "
                "cancelled."
            ]

        return fail(errors=errors) if errors else ok()

    def can_reset_to_draft(self, order):
        """
        Validate SENT/TO_APPROVE/PURCHASE -> DRAFT.

        Blocked by payment allocations, completed receipts and
        non-cancelled vendor bills.
        """
        errors = {}

        if self._has_payment_allocation(order):
            errors["payment"] = [
                "Purchase order has payment allocations and cannot be "
                "reset to draft."
            ]

        if self._has_receipt_progress(order):
            errors["receipt"] = [
                "Purchase order has received goods and cannot be "
                "reset to draft."
            ]

        if self._has_active_bill(order):
            errors["invoice"] = [
                "Purchase order has vendor bill progress and cannot be "
                "reset to draft."
            ]

        return fail(errors=errors) if errors else ok()

    # =========================================================
    # MAIN TRANSITION METHOD
    # =========================================================

    def transition(self, order, new_state):
        """
        Validate and apply a workflow transition.

        Mutates order.status but does NOT save it. The caller handles
        persistence, receipts, accounting and events.
        """
        current_state = order.status

        if current_state == new_state:
            return fail(
                errors={"status": [f"Purchase order is already {current_state}."]},
                success=False,
                changed=False,
            )

        if not self.can_transition(current_state, new_state):
            return fail(
                errors={
                    "status": [
                        f"Cannot transition from '{current_state}' "
                        f"to '{new_state}'."
                    ]
                },
                success=False,
                changed=False,
            )

        validators = {
            self.SENT: self.can_send,
            self.TO_APPROVE: self.can_request_approval,
            self.PURCHASE: self.can_confirm,
            self.DONE: self.can_mark_done,
            self.CANCELLED: self.can_cancel,
            self.DRAFT: self.can_reset_to_draft,
        }
        validation = validators[new_state](order)

        if validation.get("errors"):
            return fail(
                errors=validation["errors"],
                success=False,
                changed=False,
            )

        order.status = new_state

        return ok(
            success=True,
            changed=True,
            old_state=current_state,
            new_state=new_state,
        )

    # =========================================================
    # STATE FLAGS
    # =========================================================

    def get_flags(self, order):
        """Return workflow flags for UI logic."""
        s = order.status

        return {
            "editable": s == self.DRAFT,
            "can_delete": s == self.DRAFT,
            "can_send": s == self.DRAFT,
            "can_request_approval": s == self.SENT,
            "can_confirm": s in (self.SENT, self.TO_APPROVE),
            "can_mark_done": s == self.PURCHASE,
            "can_cancel": s in (
                self.DRAFT, self.SENT, self.TO_APPROVE, self.PURCHASE,
            ),
            "can_reset": s in (self.SENT, self.TO_APPROVE, self.PURCHASE),
            "locked": s in (self.DONE, self.CANCELLED, self.PURCHASE),
        }