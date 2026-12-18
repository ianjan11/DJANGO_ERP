from decimal import Decimal

from django.core.exceptions import ValidationError

from inventory.models import StockLocation, StockMove, StockPicking
from tests.base.stock_test_case import StockTestCase
from tests.factories.product_factory import ProductFactory
from tests.factories.stock_helpers import get_bin
from tests.factories.stock_picking_factory import StockPickingFactory
from tests.factories.stock_quant_factory import StockQuantFactory
from tests.factories.warehouse_factory import WarehouseFactory

U = StockLocation.Usage
S = StockPicking.Status
MS = StockMove.Status


class PickingTypeResolutionTests(StockTestCase):
    """The factory must build pickings from the warehouse's own picking types."""

    def test_each_kind_uses_the_matching_warehouse_type(self):
        cases = {
            "receipt": "in_type",
            "delivery": "out_type",
            "customer_return": "cust_return_type",
            "supplier_return": "sup_return_type",
        }
        for kind, attr in cases.items():
            with self.subTest(kind=kind):
                picking = StockPickingFactory.create(company=self.company, kind=kind)
                picking_type = getattr(self.warehouse, attr)
                self.assertEqual(picking.picking_type, picking_type)
                self.assertEqual(picking.warehouse, self.warehouse)
                self.assertEqual(picking.company, self.company)
                self.assertEqual(picking.source_location, picking_type.default_source_location)
                self.assertEqual(picking.dest_location, picking_type.default_dest_location)

    def test_receipt_locations(self):
        picking = StockPickingFactory.receipt(company=self.company)
        self.assertEqual(picking.source_location.usage, U.SUPPLIER)
        self.assertEqual(picking.dest_location, self.stock)

    def test_delivery_locations(self):
        picking = StockPickingFactory.delivery(company=self.company)
        self.assertEqual(picking.source_location, self.stock)
        self.assertEqual(picking.dest_location.usage, U.CUSTOMER)

    def test_internal_picking_gets_a_distinct_destination(self):
        # Warehouse default for Internal Transfers is Stock -> Stock.
        picking = StockPickingFactory.internal(company=self.company)
        self.assertEqual(picking.source_location, self.stock)
        self.assertNotEqual(picking.dest_location, picking.source_location)
        self.assertEqual(picking.dest_location.usage, U.INTERNAL)
        self.assertEqual(picking.dest_location.parent, self.stock)

    def test_explicit_internal_destination_is_respected(self):
        bin_b = get_bin(self.warehouse, name="Bin B")
        picking = StockPickingFactory.internal(company=self.company, dest_location=bin_b)
        self.assertEqual(picking.dest_location, bin_b)

    def test_archived_type_is_rejected_on_one_step_warehouse(self):
        for kind in ("pick", "pack", "qc", "storage"):
            with self.subTest(kind=kind):
                with self.assertRaises(ValueError):
                    StockPickingFactory.create(company=self.company, kind=kind)

    def test_multi_step_warehouse_types(self):
        wh = WarehouseFactory.create(
            company=self.company, reception_steps="two_steps", delivery_steps="pick_ship")

        receipt = StockPickingFactory.create(warehouse=wh, kind="receipt")
        self.assertEqual(receipt.dest_location, wh.wh_input_stock_loc)

        storage = StockPickingFactory.create(warehouse=wh, kind="storage")
        self.assertEqual(storage.source_location, wh.wh_input_stock_loc)
        self.assertEqual(storage.dest_location, wh.lot_stock)

        pick = StockPickingFactory.create(warehouse=wh, kind="pick")
        self.assertEqual(pick.source_location, wh.lot_stock)
        self.assertEqual(pick.dest_location, wh.wh_output_stock_loc)

        delivery = StockPickingFactory.create(warehouse=wh, kind="delivery")
        self.assertEqual(delivery.source_location, wh.wh_output_stock_loc)

    def test_names_use_type_prefix_and_increment(self):
        first = StockPickingFactory.receipt(company=self.company)
        second = StockPickingFactory.receipt(company=self.company)
        delivery = StockPickingFactory.delivery(company=self.company)
        code = self.warehouse.code
        self.assertEqual(first.name, f"{code}/IN/00001")
        self.assertEqual(second.name, f"{code}/IN/00002")
        self.assertEqual(delivery.name, f"{code}/OUT/00001")


class PickingLifecycleTests(StockTestCase):

    def test_new_picking_with_moves_is_draft(self):
        other = ProductFactory.create(company=self.company)
        picking = StockPickingFactory.receipt(
            company=self.company, moves=[(self.product, 10), (other, 5)])
        self.assertEqual(picking.status, S.DRAFT)
        self.assertEqual(picking.moves.count(), 2)
        self.assertTrue(all(m.status == MS.DRAFT for m in picking.moves.all()))

    def test_confirmed_receipt_is_ready_immediately(self):
        # A vendor source is virtual: nothing to reserve, so the move is Available.
        picking = StockPickingFactory.receipt(
            company=self.company, moves=[(self.product, 10)], state="confirmed")
        self.assertEqual(picking.status, S.ASSIGNED)

    def test_confirmed_delivery_without_stock_is_waiting(self):
        picking = StockPickingFactory.delivery(
            company=self.company, moves=[(self.product, 5)], state="confirmed")
        self.assertEqual(picking.status, S.CONFIRMED)

    def test_assign_delivery_reserves_available_stock(self):
        StockQuantFactory.create(product=self.product, quantity=20, location=self.stock)
        picking = StockPickingFactory.delivery(
            company=self.company, moves=[(self.product, 5)], state="assigned")
        move = picking.moves.get()
        self.assertEqual(move.status, MS.ASSIGNED)
        self.assertEqual(picking.status, S.ASSIGNED)
        self.assertEqual(sum(l.quantity for l in move.lines.all()), Decimal("5"))

    def test_assign_delivery_without_stock_stays_waiting(self):
        picking = StockPickingFactory.delivery(
            company=self.company, moves=[(self.product, 5)], state="assigned")
        self.assertEqual(picking.status, S.CONFIRMED)

    def test_cancel_draft_picking_cancels_moves(self):
        picking = StockPickingFactory.receipt(
            company=self.company, moves=[(self.product, 10)])
        picking.cancel()
        picking.refresh_from_db()
        self.assertEqual(picking.status, S.CANCELLED)
        self.assertEqual(picking.moves.get().status, MS.CANCELLED)

    def test_cancel_completed_picking_is_refused(self):
        picking = StockPickingFactory.receipt(
            company=self.company, moves=[(self.product, 10)], state="done")
        with self.assertRaises(ValidationError):
            picking.cancel()


class PickingValidationTests(StockTestCase):

    def test_validate_receipt_adds_stock(self):
        picking = StockPickingFactory.receipt(
            company=self.company, moves=[(self.product, 10)], state="done")
        self.assertEqual(picking.status, S.COMPLETED)
        self.assertIsNotNone(picking.date_done)
        self.assertEqual(picking.moves.get().status, MS.COMPLETED)
        self.assertEqual(self.on_hand(), Decimal("10"))

    def test_validate_delivery_removes_stock(self):
        StockQuantFactory.create(product=self.product, quantity=20, location=self.stock)
        picking = StockPickingFactory.delivery(
            company=self.company, moves=[(self.product, 5)], state="done")
        self.assertEqual(picking.status, S.COMPLETED)
        self.assertEqual(self.on_hand(), Decimal("15"))

    def test_validate_internal_transfer_moves_stock_between_bins(self):
        StockQuantFactory.create(product=self.product, quantity=10, location=self.stock)
        picking = StockPickingFactory.internal(
            company=self.company, moves=[(self.product, 4)], state="done")
        self.assertEqual(picking.status, S.COMPLETED)
        self.assertEqual(self.on_hand(location=self.stock), Decimal("6"))
        self.assertEqual(self.on_hand(location=picking.dest_location), Decimal("4"))

    def test_validate_with_nothing_reserved_is_refused(self):
        picking = StockPickingFactory.delivery(
            company=self.company, moves=[(self.product, 5)], state="confirmed")
        with self.assertRaises(ValidationError):
            picking.validate()
        self.assertEqual(self.on_hand(), Decimal("0"))

    def test_validate_twice_is_refused(self):
        picking = StockPickingFactory.receipt(
            company=self.company, moves=[(self.product, 10)], state="done")
        with self.assertRaises(ValidationError):
            picking.validate()
        self.assertEqual(self.on_hand(), Decimal("10"))

    def test_partial_delivery_creates_backorder(self):
        StockQuantFactory.create(product=self.product, quantity=3, location=self.stock)
        picking = StockPickingFactory.delivery(
            company=self.company, moves=[(self.product, 5)], state="assigned")
        self.assertEqual(picking.moves.get().status, MS.PARTIALLY_AVAILABLE)

        backorder = picking.validate(create_backorder=True)

        picking.refresh_from_db()
        self.assertEqual(picking.status, S.COMPLETED)
        self.assertIsNotNone(backorder)
        self.assertEqual(backorder.backorder_of_id, picking.pk)
        self.assertTrue(picking.has_backorder)
        self.assertEqual(backorder.moves.get().quantity, Decimal("2"))
        self.assertEqual(picking.moves.get().quantity, Decimal("3"))
        self.assertEqual(self.on_hand(), Decimal("0"))

    def test_partial_delivery_without_backorder_cancels_remainder(self):
        StockQuantFactory.create(product=self.product, quantity=3, location=self.stock)
        picking = StockPickingFactory.delivery(
            company=self.company, moves=[(self.product, 5)], state="assigned")

        backorder = picking.validate(create_backorder=False)

        self.assertIsNone(backorder)
        picking.refresh_from_db()
        self.assertEqual(picking.status, S.COMPLETED)
        self.assertFalse(picking.has_backorder)
        cancelled = StockMove.objects.get(product=self.product, status=MS.CANCELLED)
        self.assertEqual(cancelled.quantity, Decimal("2"))