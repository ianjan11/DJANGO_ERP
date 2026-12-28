from accounting.models import AccountMove
from core.utils.result import ok, fail
from inventory.models import StockPicking


class SalesOrdersStateService:
    """
    Controls Sales Order workflow state and transitions.

    Responsibilities:
    - state transitions
    - workflow locks
    - edit permissions
    - confirmation guards
    - cancellation rules
    - reset-to-draft rules

    Does NOT:
    - save the order
    - update order lines
    - calculate totals
    - validate stock availability
    - cancel deliveries
    - create/reverse accounting moves
    - render templates
    """

    # =========================================================
    # WORKFLOW STATES
    # =========================================================

    DRAFT = "DRAFT"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"

    STATUS = (
        (DRAFT, "Quotation"),
        (CONFIRMED, "Sales Order"),
        (CANCELLED, "Cancelled"),
    )

    ALLOWED_TRANSITIONS = {
        DRAFT: [CONFIRMED, CANCELLED],
        CONFIRMED: [CANCELLED, DRAFT],
        CANCELLED: [],
    }

    PAYMENT_LOCKED_STATES = ("partial", "paid")
    ORDER_ORIGIN = "sales_order"

    # =========================================================
    # INTERNAL QUERIES
    # =========================================================

    def _has_delivery_progress(self, order):
        """True if any non-cancelled delivery has physically completed."""
        return (
            order.pickings
            .exclude(status=StockPicking.Status.CANCELLED)
            .filter(status=StockPicking.Status.COMPLETED)
            .exists()
        )

    def _has_active_invoice(self, order):
        """True if the order has any invoice that is not cancelled."""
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

    # =========================================================
    # STATE CHECKS
    # =========================================================

    def can_transition(self, current_state, new_state):
        """Check whether a workflow transition is allowed."""
        return new_state in self.ALLOWED_TRANSITIONS.get(current_state, [])

    def is_editable(self, order):
        """Only DRAFT orders are directly editable."""
        return order.status == self.DRAFT

    def can_delete(self, order):
        """Only DRAFT orders may be hard-deleted (the rest stay for audit)."""
        return order.status == self.DRAFT

    # =========================================================
    # TRANSITION VALIDATION
    # =========================================================

    def can_confirm(self, order):
        """Validate DRAFT -> CONFIRMED."""
        errors = {}

        if not order.partner_id:
            errors["partner"] = ["Sales Order requires a customer."]
        if not order.lines.exists():
            errors["lines"] = ["Sales Order requires at least one line item."]

        return fail(errors=errors) if errors else ok()

    def can_cancel(self, order):
        """
        Validate cancelling a Sales Order.

        Blocked by: payment allocations, completed
        deliveries (use returns instead) and non-cancelled invoices.

        Does NOT cancel deliveries, reverse accounting, save the order
        or check user permissions.
        """
        errors = {}

        if self._has_payment_allocation(order):
            errors["payment"] = [
                "Sales Order has payment allocations and cannot be "
                "cancelled. Remove the payment allocation first."
            ]

        if self._has_delivery_progress(order):
            errors["delivery"] = [
                "Sales Order has delivery progress and cannot be "
                "cancelled. Process delivered goods through returns instead."
            ]

        if self._has_active_invoice(order):
            errors["invoice"] = [
                "Sales Order has invoice progress and cannot be cancelled."
            ]

        return fail(errors=errors) if errors else ok()

    def can_reset_to_draft(self, order):
        """
        Validate CONFIRMED -> DRAFT.

        Blocked by payment allocations, completed deliveries and
        non-cancelled invoices. Pending deliveries are not a blocker;
        the reset operation cancels them.
        """
        errors = {}

        if self._has_payment_allocation(order):
            errors["payment"] = [
                "Sales Order has payment allocations and cannot be "
                "reset to draft."
            ]

        if self._has_delivery_progress(order):
            errors["delivery"] = [
                "Sales Order has delivery progress and cannot be "
                "reset to draft."
            ]

        if self._has_active_invoice(order):
            errors["invoice"] = [
                "Sales Order has invoice progress and cannot be "
                "reset to draft."
            ]

        return fail(errors=errors) if errors else ok()

    # =========================================================
    # MAIN TRANSITION METHOD
    # =========================================================

    def transition(self, order, new_state):
        """
        Validate and apply a workflow transition.

        Mutates order.status but does NOT save it. The caller saves the
        order and handles deliveries, stock, accounting and events.
        """
        current_state = order.status

        if current_state == new_state:
            return fail(
                errors={"status": [f"Order is already {current_state}."]},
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
            self.CONFIRMED: self.can_confirm,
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
        can = lambda target: self.can_transition(order.status, target)
        return {
            "editable": self.is_editable(order),
            "can_delete": self.can_delete(order),
            "can_confirm": can(self.CONFIRMED),
            "can_cancel": can(self.CANCELLED),
            "can_reset_to_draft": can(self.DRAFT),
            "locked": order.status in (self.CANCELLED, self.CONFIRMED),
            "can_create_invoice": (
                order.status == self.CONFIRMED
                and order.invoice_status == "to_invoice"
            ),
        }