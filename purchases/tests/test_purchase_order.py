from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from inventory.models import StockLocation
from tests.base.stock_test_case import StockTestCase
from tests.factories.product_factory import ProductFactory
from tests.factories.purchase_order_factory import PurchaseOrderFactory


class PurchaseOrderCreationTests(StockTestCase):

    def make(self, **kwargs):
        kwargs.setdefault("lines", [(self.product, 10)])
        return PurchaseOrderFactory.create(company=self.company, user=self.user, **kwargs)

    def test_draft_defaults(self):
        order = self.make()
        self.assertEqual(order.status, "DRAFT")
        self.assertIsNone(order.reference)
        self.assertEqual(order.fulfillment_location, self.warehouse)
        self.assertEqual(order.currency, self.company.currency)
        self.assertTrue(order.can_edit())
        self.assertTrue(order.has_items())

    def test_line_price_comes_from_product_cost(self):
        line = self.make().lines.get()
        self.assertEqual(line.price_unit, self.product.product_cost)

    def test_explicit_price_wins(self):
        order = self.make(lines=[(self.product, 4, Decimal("12.50"))])
        self.assertEqual(order.lines.get().price_unit, Decimal("12.50"))
        self.assertEqual(order.untaxed_amount, Decimal("50.00"))

    def test_totals_without_taxes(self):
        order = self.make(lines=[(self.product, 10, Decimal("20.00"))])
        self.assertEqual(order.untaxed_amount, Decimal("200.00"))
        self.assertEqual(order.total_amount, Decimal("200.00"))

    def test_reference_unique_per_company(self):
        self.make(reference="PO-1")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make(reference="PO-1")


class PurchaseOrderConfirmationTests(StockTestCase):

    def make(self, **kwargs):
        kwargs.setdefault("lines", [(self.product, 10)])
        return PurchaseOrderFactory.create(company=self.company, user=self.user, **kwargs)

    def test_confirm_sets_status_and_reference(self):
        order = self.make(state="confirmed")
        self.assertEqual(order.status, "PURCHASE")
        self.assertIsNotNone(order.reference)
        self.assertFalse(order.can_edit())

    def test_confirm_creates_receipt_from_vendor(self):
        order = self.make(state="confirmed")
        picking = order.pickings.get()
        self.assertEqual(picking.picking_type, self.warehouse.in_type)
        self.assertEqual(picking.purchase_order, order)
        self.assertEqual(picking.source_location.usage, StockLocation.Usage.SUPPLIER)
        move = picking.moves.get()
        self.assertEqual(move.quantity, Decimal("10"))
        self.assertEqual(move.purchase_line, order.lines.get())

    def test_confirm_twice_is_refused(self):
        order = self.make(state="confirmed")
        with self.assertRaises(ValidationError):
            order.confirm()
        self.assertEqual(order.pickings.count(), 1)

    def test_confirm_without_items_is_refused(self):
        order = self.make(lines=[])
        with self.assertRaises(ValidationError):
            order.confirm()

    def test_service_lines_create_no_receipt(self):
        service = ProductFactory.create(company=self.company, product_type="service")
        order = self.make(lines=[(service, 1, Decimal("30.00"))], state="confirmed")
        self.assertEqual(order.status, "PURCHASE")
        self.assertEqual(order.pickings.count(), 0)

    def test_validating_the_receipt_adds_stock(self):
        order = self.make(state="confirmed")
        order.pickings.get().validate(user=self.user)
        self.assertEqual(self.on_hand(), Decimal("10"))