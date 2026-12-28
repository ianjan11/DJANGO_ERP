from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.services.order_invoice_status import refresh_invoice_status
from inventory.models import StockLocation, StockPicking
from sales.models import SalesOrder, SalesOrderLine
from tests.base.stock_test_case import StockTestCase
from tests.factories.sales_order_factory import SalesOrderFactory


class SalesOrderCreationTests(StockTestCase):

    def make(self, **kwargs):
        kwargs.setdefault("lines", [(self.product, 5, Decimal("100.00"))])
        return SalesOrderFactory.create(company=self.company, user=self.user, **kwargs)

    def test_draft_order_defaults(self):
        order = self.make()
        self.assertEqual(order.status, "DRAFT")
        self.assertEqual(order.company, self.company)
        self.assertEqual(order.fulfillment_location, self.warehouse)
        self.assertEqual(order.currency, self.company.currency)
        self.assertEqual(order.created_by, self.user)
        self.assertIsNone(order.order_number)
        self.assertTrue(order.has_items())

    def test_order_without_lines_has_no_items(self):
        order = self.make(lines=[])
        self.assertFalse(order.has_items())

    def test_line_copies_product_cost_from_product(self):
        order = self.make()
        line = order.lines.get()
        self.assertEqual(line.product, self.product)
        self.assertEqual(line.quantity, Decimal("5"))
        self.assertEqual(line.product_cost, self.product.product_cost.quantize(Decimal("0.01")))

    def test_line_price_defaults_to_product_price(self):
        order = self.make(lines=[(self.product, 1)])
        self.assertEqual(order.lines.get().price_unit, self.product.default_price)

    def test_totals_without_taxes(self):
        order = self.make(lines=[(self.product, 5, Decimal("100.00"))])
        self.assertEqual(order.untaxed_amount, Decimal("500.00"))
        self.assertEqual(order.total_tax, Decimal("0.00"))
        self.assertEqual(order.total_amount, Decimal("500.00"))

    def test_profit_is_revenue_minus_cost(self):
        order = self.make(lines=[(self.product, 5, Decimal("100.00"))])
        cost = self.product.product_cost.quantize(Decimal("0.01"))
        self.assertEqual(order.total_profit(), Decimal("500.00") - 5 * cost)

    def test_invoice_status_is_nothing_to_invoice_before_invoicing(self):
        order = self.make()
        refresh_invoice_status(order)
        order.refresh_from_db()
        self.assertEqual(order.invoice_status, "no")

    def test_order_number_unique_per_company(self):
        self.make(order_number="SO-1")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make(order_number="SO-1")


class SalesOrderLineValidationTests(StockTestCase):

    def line(self, **kwargs):
        order = SalesOrderFactory.create(company=self.company, user=self.user)
        data = dict(sales_order=order, product=self.product,
                    quantity=Decimal("1"), price_unit=Decimal("10"))
        data.update(kwargs)
        return SalesOrderLine(**data)

    def test_negative_quantity_is_refused(self):
        with self.assertRaises(ValidationError):
            self.line(quantity=Decimal("-1")).clean()

    def test_negative_price_is_refused(self):
        with self.assertRaises(ValidationError):
            self.line(price_unit=Decimal("-1")).clean()


class SalesOrderConfirmationTests(StockTestCase):

    def test_confirm_assigns_number_and_status(self):
        order = SalesOrderFactory.create(
            company=self.company, user=self.user,
            lines=[(self.product, 5, Decimal("100.00"))], state="confirmed")

        self.assertEqual(order.status, "CONFIRMED")
        self.assertIsNotNone(order.order_number)

    def test_confirm_creates_delivery_from_warehouse(self):
        order = SalesOrderFactory.create(
            company=self.company, user=self.user,
            lines=[(self.product, 5, Decimal("100.00"))], state="confirmed")
        picking = order.pickings.get()
        self.assertEqual(picking.picking_type, self.warehouse.out_type)
        self.assertEqual(picking.sales_order, order)
        self.assertEqual(picking.dest_location.usage, StockLocation.Usage.CUSTOMER)
        move = picking.moves.get()
        self.assertEqual(move.product, self.product)
        self.assertEqual(move.quantity, Decimal("5"))
        self.assertEqual(move.sale_line, order.lines.get())