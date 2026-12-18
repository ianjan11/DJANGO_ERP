"""
StockPicking._post_valuation: which accounting entry each picking type produces, and how the
answer changes when a purchase order / sales order line is (or is not) behind the moves.

  PickingPostingRoutingTests  - valuation + the four accounting services are mocked, so these
                                only test the DISPATCH rules in StockPicking._post_valuation.
  PickingPostingEntryTests    - real valuation, real journal entries.

Real-entry amounts are computed from the product's cost (ProductFactory), never hard-coded.
"""
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.core.exceptions import ValidationError

from accounting.models import AccountMove
from accounting.services.account_resolver import Role, resolve_account
from inventory.models import StockLocation, StockMove, StockPicking
from tests.base.stock_test_case import StockTestCase
from tests.factories.product_factory import ProductFactory
from tests.factories.purchase_order_factory import PurchaseOrderFactory
from tests.factories.sales_order_factory import SalesOrderFactory
from tests.factories.stock_quant_factory import StockQuantFactory
from tests.factories.stock_picking_factory import StockPickingFactory

VALUATION = "inventory.services.cost_and_valuation.move_valuation.value_completed_moves"
GRNI = ("accounting.services.account_move_services.vendor.purchase_grni_account_move."
        "create_valuation_for_incoming_picking")
GDNI = ("accounting.services.account_move_services.customer.sales_gdni_account_move."
        "create_valuation_for_picking")
SALES_RETURN = ("accounting.services.account_move_services.returns_valuation."
                "create_valuation_for_sales_return")
PURCHASE_RETURN = ("accounting.services.account_move_services.returns_valuation."
                   "create_valuation_for_purchase_return")

Usage = StockLocation.Usage
MS = StockMove.Status


class PostingTestCase(StockTestCase):
    patch_valuation = False          # these tests choose their own mocking

    def setUp(self):
        super().setUp()
        self.product.inventory_valuation = "automated"
        self.product.save(update_fields=["inventory_valuation"])
        self.assertIsNotNone(self.product.product_cost, "ProductFactory must set product_cost")
        self.vendors, self.customers = self.warehouse._shared_partner_locations()

    # -- builders ----------------------------------------------------------- #
    def stock_up(self, qty, product=None):
        return StockQuantFactory.create(
            product=product or self.product, location=self.stock, quantity=qty)

    def sale(self, qty=5, product=None):
        order = SalesOrderFactory.create(
            company=self.company, user=self.user, lines=[(product or self.product, qty)])
        return order, order.lines.get()

    def purchase(self, qty=10, product=None):
        order = PurchaseOrderFactory.create(
            company=self.company, user=self.user, lines=[(product or self.product, qty)])
        return order, order.lines.get()

    def value(self, qty):
        return (Decimal(qty) * self.product.product_cost).quantize(Decimal("0.01"))

    def picking(self, kind, moves, **kwargs):
        return StockPickingFactory.create(
            company=self.company, kind=kind, moves=moves, state="done", user=self.user, **kwargs)


# --------------------------------------------------------------------------- #
# Dispatch rules (mocked)
# --------------------------------------------------------------------------- #
class PickingPostingRoutingTests(PostingTestCase):

    def setUp(self):
        super().setUp()
        self.mocks = {
            "grni": self._patch(GRNI),
            "gdni": self._patch(GDNI),
            "sales_return": self._patch(SALES_RETURN),
            "purchase_return": self._patch(PURCHASE_RETURN),
        }
        self.valuation = self._patch(VALUATION, side_effect=self._fake_valuation)

    def _patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    @staticmethod
    def _fake_valuation(picking, user):
        return [SimpleNamespace(move=m)
                for m in picking.moves.filter(status=StockMove.Status.COMPLETED)]

    def assert_posted_by(self, expected, picking):
        """Exactly one service ran (or none, if expected is None), and it got this picking."""
        for name, service in self.mocks.items():
            if name == expected:
                service.assert_called_once()
                self.assertEqual(service.call_args[0][0].pk, picking.pk)
                self.assertEqual(service.call_args[0][1], self.user)
            else:
                service.assert_not_called()

    # -- receipts ----------------------------------------------------------- #
    def test_receipt_with_purchase_order_uses_grni(self):
        order, line = self.purchase(10)
        picking = self.picking("receipt", [
            {"product": self.product, "quantity": 10, "purchase_line": line}],
            purchase_order=order, partner=order.partner)
        self.assert_posted_by("grni", picking)

    def test_receipt_without_purchase_order_uses_grni(self):
        picking = self.picking("receipt", [(self.product, 10)])
        self.assert_posted_by("grni", picking)

    # -- deliveries --------------------------------------------------------- #
    def test_delivery_with_sales_order_uses_gdni(self):
        self.stock_up(20)
        order, line = self.sale(5)
        picking = self.picking("delivery", [
            {"product": self.product, "quantity": 5, "sale_line": line}],
            sales_order=order, partner=order.partner)
        self.assert_posted_by("gdni", picking)

    def test_delivery_without_sales_order_uses_gdni(self):
        self.stock_up(20)
        picking = self.picking("delivery", [(self.product, 5)])
        self.assert_posted_by("gdni", picking)

    # -- customer returns --------------------------------------------------- #
    def test_customer_return_with_sale_line_uses_sales_return(self):
        order, line = self.sale(5)
        picking = self.picking("customer_return", [
            {"product": self.product, "quantity": 2, "sale_line": line}],
            sales_order=order, partner=order.partner)
        self.assert_posted_by("sales_return", picking)

    def test_customer_return_without_sale_line_is_a_plain_receipt(self):
        picking = self.picking("customer_return", [(self.product, 2)])
        self.assert_posted_by("grni", picking)

    # -- supplier returns --------------------------------------------------- #
    def test_supplier_return_with_purchase_line_uses_purchase_return(self):
        self.stock_up(10)
        order, line = self.purchase(10)
        picking = self.picking("supplier_return", [
            {"product": self.product, "quantity": 4, "purchase_line": line}],
            partner=order.partner)
        self.assert_posted_by("purchase_return", picking)

    def test_supplier_return_without_purchase_line_is_a_plain_delivery(self):
        self.stock_up(10)
        picking = self.picking("supplier_return", [(self.product, 4)])
        self.assert_posted_by("gdni", picking)

    # -- nothing to post ---------------------------------------------------- #
    def test_internal_transfer_posts_nothing(self):
        self.stock_up(10)
        picking = self.picking("internal", [(self.product, 4)])
        self.assert_posted_by(None, picking)

    def test_manual_valuation_product_posts_nothing(self):
        manual = ProductFactory.create(company=self.company)
        manual.inventory_valuation = "manual"
        manual.save(update_fields=["inventory_valuation"])
        picking = self.picking("receipt", [(manual, 10)])
        self.assert_posted_by(None, picking)

    def test_no_valuations_posts_nothing(self):
        self.valuation.side_effect = None
        self.valuation.return_value = []
        picking = self.picking("receipt", [(self.product, 10)])
        self.assert_posted_by(None, picking)

    def test_incoming_direction_on_an_internal_type_posts_nothing(self):
        # vendor -> stock, but the picking type is "internal": not a receipt, so no accounting.
        picking = self.picking("internal", [(self.product, 4)], source_location=self.vendors)
        self.assert_posted_by(None, picking)

    def test_return_mixing_sale_and_purchase_lines_is_refused(self):
        s_order, s_line = self.sale(5)
        p_order, p_line = self.purchase(5)
        picking = StockPickingFactory.create(
            company=self.company, kind="customer_return", state="assigned", user=self.user,
            moves=[
                {"product": self.product, "quantity": 1, "sale_line": s_line},
                {"product": self.product, "quantity": 1, "purchase_line": p_line},
            ])

        # validate() completes the moves, then _post_valuation -> _return_kind refuses the mix.
        with self.assertRaises(ValidationError):
            picking.validate(user=self.user)

        # validate() is atomic: nothing was completed or posted.
        picking.refresh_from_db()
        self.assertNotEqual(picking.status, StockPicking.Status.COMPLETED)
        self.assertEqual(self.on_hand(), Decimal("0"))
        for service in self.mocks.values():
            service.assert_not_called()


# --------------------------------------------------------------------------- #
# Real journal entries
# --------------------------------------------------------------------------- #
class PickingPostingEntryTests(PostingTestCase):

    def setUp(self):
        super().setUp()
        self.inventory = resolve_account(Role.INVENTORY, company=self.company, product=self.product)
        self.grni = resolve_account(Role.STOCK_INPUT, company=self.company, product=self.product)
        self.gdni = resolve_account(Role.STOCK_OUTPUT, company=self.company, product=self.product)
        self.gain = resolve_account(Role.ADJUSTMENT_GAIN, company=self.company)
        self.expense = resolve_account(Role.ADJUSTMENT_EXPENSE, company=self.company)

    def entry(self, picking):
        picking.refresh_from_db()
        move = picking.account_move
        self.assertIsNotNone(move, "picking has no account move")
        self.assertEqual(move.state, AccountMove.State.POSTED)
        self.assertEqual(move.move_type, AccountMove.MoveType.ENTRY)
        self.assertEqual(move.company, self.company)
        self.assertTrue(move.is_balanced())
        self.assertEqual(move.origin_id, picking.pk)
        return move

    def line(self, move, account):
        return move.lines.get(account=account)

    # -- receipts ----------------------------------------------------------- #
    def test_receipt_with_purchase_order_debits_inventory_credits_tagged_grni(self):
        order, po_line = self.purchase(10)
        picking = self.picking("receipt", [
            {"product": self.product, "quantity": 10, "purchase_line": po_line}],
            purchase_order=order, partner=order.partner)

        move = self.entry(picking)
        self.assertEqual(move.origin_type, "receiving")
        self.assertEqual(self.line(move, self.inventory).debit, self.value(10))
        grni = self.line(move, self.grni)
        self.assertEqual(grni.credit, self.value(10))
        self.assertEqual(grni.source_line_id, po_line.pk)          # cleared later by the vendor bill

    def test_receipt_from_supplier_without_po_credits_untagged_grni(self):
        partner = SalesOrderFactory.create(company=self.company).partner
        picking = self.picking("receipt", [(self.product, 10)], partner=partner)

        move = self.entry(picking)
        self.assertEqual(self.line(move, self.inventory).debit, self.value(10))
        grni = self.line(move, self.grni)
        self.assertEqual(grni.credit, self.value(10))
        self.assertIsNone(grni.source_line_id)
        self.assertTrue(move.ref.startswith("Stock receipt valuation"))

    def test_receipt_from_supplier_without_po_and_partner_is_refused(self):
        with self.assertRaises(ValidationError):
            self.picking("receipt", [(self.product, 10)])
        self.assertEqual(self.on_hand(), Decimal("0"))             # whole validation rolled back

    def test_opening_stock_credits_adjustment_gain(self):
        adjustment = StockLocation._get_or_create_shared("Inventory adjustment", Usage.INVENTORY)
        picking = self.picking("receipt", [(self.product, 10)], source_location=adjustment)

        move = self.entry(picking)
        self.assertEqual(self.line(move, self.inventory).debit, self.value(10))
        self.assertEqual(self.line(move, self.gain).credit, self.value(10))
        self.assertTrue(move.ref.startswith("Direct receipt valuation"))

    # -- deliveries --------------------------------------------------------- #
    def test_delivery_with_sales_order_debits_tagged_gdni_credits_inventory(self):
        self.stock_up(20)
        order, so_line = self.sale(5)
        picking = self.picking("delivery", [
            {"product": self.product, "quantity": 5, "sale_line": so_line}],
            sales_order=order, partner=order.partner)

        move = self.entry(picking)
        self.assertEqual(move.origin_type, "delivery")
        self.assertEqual(self.line(move, self.inventory).credit, self.value(5))
        gdni = self.line(move, self.gdni)
        self.assertEqual(gdni.debit, self.value(5))
        self.assertEqual(gdni.source_line_id, so_line.pk)          # cleared later by the invoice
        self.assertEqual(self.on_hand(), Decimal("15"))

    def test_delivery_without_sales_order_debits_adjustment_expense(self):
        self.stock_up(20)
        picking = self.picking("delivery", [(self.product, 5)])

        move = self.entry(picking)
        self.assertEqual(self.line(move, self.inventory).credit, self.value(5))
        expense = self.line(move, self.expense)
        self.assertEqual(expense.debit, self.value(5))
        self.assertIsNone(expense.source_line_id)
        self.assertTrue(move.ref.startswith("Direct outgoing valuation"))

    # -- returns ------------------------------------------------------------ #
    def test_sales_return_before_invoicing_nets_against_the_delivery_gdni(self):
        self.stock_up(20)
        order, so_line = self.sale(5)
        delivery = self.picking("delivery", [
            {"product": self.product, "quantity": 5, "sale_line": so_line}],
            sales_order=order, partner=order.partner)
        delivered = delivery.moves.get()

        ret = self.picking("customer_return", [{
            "product": self.product, "quantity": 2, "sale_line": so_line,
            "origin_returned_move": delivered}],
            sales_order=order, partner=order.partner)

        move = self.entry(ret)
        self.assertEqual(move.origin_type, "sales_return")
        self.assertEqual(self.line(move, self.inventory).debit, self.value(2))
        self.assertEqual(self.line(move, self.gdni).credit, self.value(2))
        self.assertEqual(self.on_hand(), Decimal("17"))

    def test_purchase_return_before_billing_nets_against_the_receipt_grni(self):
        order, po_line = self.purchase(10)
        receipt = self.picking("receipt", [
            {"product": self.product, "quantity": 10, "purchase_line": po_line}],
            purchase_order=order, partner=order.partner)
        received = receipt.moves.get()

        ret = self.picking("supplier_return", [{
            "product": self.product, "quantity": 4, "purchase_line": po_line,
            "origin_returned_move": received}],
            purchase_order=order, partner=order.partner)

        move = self.entry(ret)
        self.assertEqual(move.origin_type, "purchase_return")
        self.assertEqual(self.line(move, self.grni).debit, self.value(4))
        self.assertEqual(self.line(move, self.inventory).credit, self.value(4))
        self.assertEqual(self.on_hand(), Decimal("6"))

    # -- no entry / idempotence -------------------------------------------- #
    def test_internal_transfer_has_no_account_move(self):
        self.stock_up(10)
        picking = self.picking("internal", [(self.product, 4)])
        picking.refresh_from_db()
        self.assertEqual(picking.status, StockPicking.Status.COMPLETED)
        self.assertIsNone(picking.account_move)

    def test_manual_valuation_product_has_no_account_move(self):
        manual = ProductFactory.create(company=self.company)
        manual.inventory_valuation = "manual"
        manual.save(update_fields=["inventory_valuation"])
        picking = self.picking("receipt", [(manual, 10)])
        picking.refresh_from_db()
        self.assertIsNone(picking.account_move)
        self.assertEqual(self.on_hand(manual), Decimal("10"))

    def test_valuing_a_picking_twice_returns_the_same_move(self):
        from accounting.services.account_move_services.vendor.purchase_grni_account_move import (
            create_valuation_for_incoming_picking)
        order, po_line = self.purchase(10)
        picking = self.picking("receipt", [
            {"product": self.product, "quantity": 10, "purchase_line": po_line}],
            purchase_order=order, partner=order.partner)
        first = self.entry(picking)
        again = create_valuation_for_incoming_picking(picking, self.user)
        self.assertEqual(again.pk, first.pk)
        self.assertEqual(AccountMove.objects.filter(origin_id=picking.pk,
                                                    origin_type="receiving").count(), 1)