from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from inventory.models import Product, StockMove
from tests.base.stock_test_case import StockTestCase
from tests.factories.product_factory import ProductFactory
from tests.factories.stock_move_factory import StockMoveFactory
from tests.factories.stock_picking_factory import StockPickingFactory
from tests.factories.stock_quant_factory import StockQuantFactory

S = StockMove.Status


class StockMoveCreationTests(StockTestCase):

    def setUp(self):
        super().setUp()
        self.receipt = StockPickingFactory.receipt(company=self.company)
        self.delivery = StockPickingFactory.delivery(company=self.company)

    def test_move_inherits_from_picking_and_product(self):
        move = StockMoveFactory.create(picking=self.receipt, product=self.product, quantity=10)
        self.assertEqual(move.status, S.DRAFT)
        self.assertEqual(move.quantity, Decimal("10"))
        self.assertEqual(move.company, self.company)
        self.assertEqual(move.picking_type, self.receipt.picking_type)
        self.assertEqual(move.source_location, self.receipt.source_location)
        self.assertEqual(move.dest_location, self.receipt.dest_location)
        self.assertEqual(move.product_uom, self.product.uom)

    def test_move_type_is_derived_from_location_usage(self):
        receipt = StockMoveFactory.create(picking=self.receipt, product=self.product)
        sale = StockMoveFactory.create(picking=self.delivery, product=self.product)
        transfer = StockMoveFactory.create(
            picking=StockPickingFactory.internal(company=self.company), product=self.product)
        self.assertEqual(receipt.move_type, "RECEIPT")
        self.assertEqual(sale.move_type, "SALES")
        self.assertEqual(transfer.move_type, "TRANSFER")

    def test_quantity_in_storage_uom_matches_for_storage_uom(self):
        move = StockMoveFactory.create(picking=self.receipt, product=self.product, quantity=7)
        self.assertEqual(move.quantity_in_storage_uom, Decimal("7"))

    def test_locations_required_without_picking(self):
        with self.assertRaises(ValueError):
            StockMoveFactory.create(product=self.product, quantity=1)

    def test_zero_quantity_violates_constraint(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            StockMoveFactory.create(picking=self.receipt, product=self.product, quantity=0)

    def test_same_source_and_destination_is_refused(self):
        move = StockMove(
            product=self.product, quantity=1,
            source_location=self.stock, dest_location=self.stock)
        with self.assertRaises(ValidationError):
            move.clean()

    def test_view_location_is_refused(self):
        move = StockMove(
            product=self.product, quantity=1,
            source_location=self.stock, dest_location=self.warehouse.view_location)
        with self.assertRaises(ValidationError):
            move.clean()

    def test_service_product_cannot_be_moved(self):
        service = ProductFactory.create(company=self.company, product_type="service")
        with self.assertRaises(ValidationError):
            StockMoveFactory.create(picking=self.receipt, product=service, quantity=1)


class StockMoveStateTests(StockTestCase):

    def test_confirm_receipt_is_available(self):
        picking = StockPickingFactory.receipt(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=5, state="confirmed")
        self.assertEqual(move.status, S.ASSIGNED)

    def test_confirm_delivery_without_stock_waits_for_availability(self):
        picking = StockPickingFactory.delivery(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=5, state="confirmed")
        self.assertEqual(move.status, S.CONFIRMED)

    def test_assign_reserves_stock(self):
        StockQuantFactory.create(product=self.product, quantity=20, location=self.stock)
        picking = StockPickingFactory.delivery(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=5, state="assigned")
        self.assertEqual(move.status, S.ASSIGNED)
        self.assertEqual(sum(l.quantity for l in move.lines.all()), Decimal("5"))

    def test_assign_with_partial_stock_is_partially_available(self):
        StockQuantFactory.create(product=self.product, quantity=3, location=self.stock)
        picking = StockPickingFactory.delivery(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=5, state="assigned")
        self.assertEqual(move.status, S.PARTIALLY_AVAILABLE)

    def test_unreserve_releases_lines(self):
        StockQuantFactory.create(product=self.product, quantity=20, location=self.stock)
        picking = StockPickingFactory.delivery(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=5, state="assigned")

        move.unreserve()
        move.refresh_from_db()

        self.assertEqual(move.lines.count(), 0)
        self.assertEqual(move.status, S.CONFIRMED)


class StockMoveCompletionTests(StockTestCase):

    def test_complete_receipt_adds_stock(self):
        picking = StockPickingFactory.receipt(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=10, state="done")
        self.assertEqual(move.status, S.COMPLETED)
        self.assertIsNotNone(move.completed_at)
        self.assertEqual(self.on_hand(), Decimal("10"))

    def test_complete_delivery_removes_stock(self):
        StockQuantFactory.create(product=self.product, quantity=20, location=self.stock)
        picking = StockPickingFactory.delivery(company=self.company)
        StockMoveFactory.create(
            picking=picking, product=self.product, quantity=5, state="done")
        self.assertEqual(self.on_hand(), Decimal("15"))

    def test_complete_without_reservation_is_refused(self):
        picking = StockPickingFactory.delivery(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=5, state="confirmed")
        with self.assertRaises(ValidationError):
            move.complete()

    def test_complete_twice_is_refused(self):
        picking = StockPickingFactory.receipt(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=10, state="done")
        with self.assertRaises(ValidationError):
            move.complete()
        self.assertEqual(self.on_hand(), Decimal("10"))

    def test_partial_completion_splits_remainder(self):
        StockQuantFactory.create(product=self.product, quantity=3, location=self.stock)
        picking = StockPickingFactory.delivery(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=5, state="assigned")

        remainder = move.complete()

        move.refresh_from_db()
        self.assertEqual(move.status, S.COMPLETED)
        self.assertEqual(move.quantity, Decimal("3"))
        self.assertIsNotNone(remainder)
        self.assertEqual(remainder.quantity, Decimal("2"))
        self.assertEqual(remainder.status, S.CONFIRMED)
        self.assertEqual(self.on_hand(), Decimal("0"))

    def test_over_delivery_is_refused(self):
        picking = StockPickingFactory.receipt(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=5, state="confirmed")
        move.lines.create(quantity=Decimal("10"), product_uom=self.product.uom)
        with self.assertRaises(ValidationError):
            move.complete()
        self.assertEqual(self.on_hand(), Decimal("0"))

    def test_lot_tracked_product_requires_a_lot(self):
        tracked = ProductFactory.create(company=self.company, tracking=Product.Tracking.LOT)
        picking = StockPickingFactory.receipt(company=self.company)
        move = StockMoveFactory.create(picking=picking, product=tracked, quantity=5)
        with self.assertRaises(ValidationError):
            move.complete()


class StockMoveCancelTests(StockTestCase):

    def test_cancel_draft_move(self):
        picking = StockPickingFactory.receipt(company=self.company)
        move = StockMoveFactory.create(picking=picking, product=self.product, quantity=5)
        move.cancel()
        move.refresh_from_db()
        self.assertEqual(move.status, S.CANCELLED)

    def test_cancel_releases_reservation(self):
        StockQuantFactory.create(product=self.product, quantity=20, location=self.stock)
        picking = StockPickingFactory.delivery(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=5, state="assigned")

        move.cancel()
        move.refresh_from_db()

        self.assertEqual(move.status, S.CANCELLED)
        self.assertEqual(move.lines.count(), 0)

    def test_cannot_cancel_completed_move(self):
        picking = StockPickingFactory.receipt(company=self.company)
        move = StockMoveFactory.create(
            picking=picking, product=self.product, quantity=5, state="done")
        with self.assertRaises(ValidationError):
            move.cancel()