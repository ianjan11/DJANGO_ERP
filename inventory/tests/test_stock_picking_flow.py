from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import expectedFailure

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from django.utils import timezone

from inventory.models import StockLocation, StockMove, StockPicking, StockQuant
from inventory.models.stock_move import StockMoveLine
from inventory.services.stock_Picking.allocate_stock import allocate_stock_move, build_plan
from inventory.services.stock_picking_document_service.picking_state_service import PickingStateService
from tests.base.stock_test_case import StockTestCase
from tests.factories.product_factory import ProductFactory
from tests.factories.stock_helpers import get_bin
from tests.factories.stock_picking_factory import StockPickingFactory
from tests.factories.stock_quant_factory import StockQuantFactory
from tests.factories.warehouse_factory import WarehouseFactory

S = StockPicking.Status
MS = StockMove.Status
D = Decimal


class FlowTestCase(StockTestCase):

    def stock_up(self, qty, location=None, product=None, **extra):
        return StockQuantFactory.create(
            product=product or self.product, quantity=qty, location=location or self.stock, **extra)

    def delivery(self, qty, state="assigned"):
        return StockPickingFactory.delivery(
            company=self.company, moves=[(self.product, qty)], state=state)

    def reserved(self, location=None):
        quants = StockQuant.objects.filter(product=self.product, location=location or self.stock)
        return sum((q.reserved_quantity for q in quants), D("0"))

    def line_total(self, move):
        return sum((line.quantity for line in move.lines.all()), D("0"))


# ------------------------------------------------------------------ backorder choice
class BackorderChoiceTests(FlowTestCase):

    def test_full_delivery_needs_no_choice(self):
        self.stock_up(5)
        picking = self.delivery(5)
        self.assertFalse(picking.needs_backorder())
        self.assertIsNone(picking.validate())

    def test_shortfall_without_choice_is_refused_and_changes_nothing(self):
        # Needs the create_backorder=None guard in StockPicking.validate().
        self.stock_up(3)
        picking = self.delivery(5)
        with self.assertRaisesMessage(ValidationError, "backorder"):
            picking.validate()
        picking.refresh_from_db()
        self.assertEqual(picking.status, S.ASSIGNED)
        self.assertEqual(self.on_hand(location=self.stock), D("3"))
        self.assertEqual(self.reserved(), D("3"))
        self.assertEqual(picking.moves.get().quantity, D("5"))

    def test_backorder_can_be_fulfilled_later(self):
        self.stock_up(3)
        picking = self.delivery(5)
        backorder = picking.validate(create_backorder=True)
        self.assertEqual(backorder.status, S.CONFIRMED)
        self.assertEqual(backorder.picking_type, picking.picking_type)
        self.assertEqual(backorder.partner, picking.partner)

        self.stock_up(2)
        backorder.action_assign()
        self.assertIsNone(backorder.validate())
        self.assertEqual(backorder.status, S.COMPLETED)
        self.assertEqual(self.on_hand(location=self.stock), D("0"))
        self.assertFalse(picking.has_backorder)

    def test_backorder_of_a_backorder(self):
        self.stock_up(2)
        first = self.delivery(10).validate(create_backorder=True)
        self.stock_up(3)
        first.action_assign()
        second = first.validate(create_backorder=True)
        self.assertEqual(second.backorder_of_id, first.pk)
        self.assertEqual(second.moves.get().quantity, D("5"))

    def test_unreserved_line_moves_to_backorder(self):
        other = ProductFactory.create(company=self.company)
        self.stock_up(5)
        picking = StockPickingFactory.delivery(
            company=self.company, moves=[(self.product, 5), (other, 4)], state="assigned")
        backorder = picking.validate(create_backorder=True)
        self.assertEqual(picking.moves.get().product, self.product)
        self.assertEqual(backorder.moves.get().product, other)

    def test_no_backorder_cancels_and_releases_reservation(self):
        self.stock_up(3)
        picking = self.delivery(5)
        self.assertIsNone(picking.validate(create_backorder=False))
        self.assertEqual(self.reserved(), D("0"))
        self.assertFalse(StockPicking.objects.filter(backorder_of=picking).exists())

    def test_nothing_ready_is_refused_for_both_choices(self):
        picking = self.delivery(5, state="confirmed")
        for choice in (True, False):
            with self.subTest(create_backorder=choice):
                with self.assertRaises(ValidationError):
                    picking.validate(create_backorder=choice)

    @expectedFailure  # KNOWN GAP: the button is offered although validate() refuses
    def test_validate_button_hidden_when_nothing_is_reserved(self):
        picking = self.delivery(5, state="confirmed")
        self.assertTrue(PickingStateService().check(picking, "validate").get("errors"))


# ------------------------------------------------------------------ entered quantities
class DoneQuantityTests(FlowTestCase):

    def receipt(self, *moves):
        return StockPickingFactory.receipt(
            company=self.company, moves=list(moves), state="confirmed")

    def test_partial_receipt_with_backorder(self):
        picking = self.receipt((self.product, 10))
        picking.moves.get().set_done_quantity(D("6"))
        self.assertTrue(picking.needs_backorder())
        backorder = picking.validate(create_backorder=True)
        self.assertEqual(self.on_hand(location=self.stock), D("6"))
        self.assertEqual(backorder.moves.get().quantity, D("4"))
        self.assertEqual(backorder.status, S.ASSIGNED)

    def test_partial_receipt_without_backorder(self):
        picking = self.receipt((self.product, 10))
        picking.moves.get().set_done_quantity(D("6"))
        self.assertIsNone(picking.validate(create_backorder=False))
        self.assertEqual(self.on_hand(location=self.stock), D("6"))
        cancelled = StockMove.objects.get(product=self.product, status=MS.CANCELLED)
        self.assertEqual(cancelled.quantity, D("4"))

    def test_zero_and_unentered_lines_are_left_over(self):
        zero = ProductFactory.create(company=self.company)
        unentered = ProductFactory.create(company=self.company)
        picking = self.receipt((self.product, 5), (zero, 5), (unentered, 5))
        picking.moves.get(product=self.product).set_done_quantity(D("5"))
        picking.moves.get(product=zero).set_done_quantity(D("0"))
        backorder = picking.validate(create_backorder=True)
        self.assertEqual(picking.moves.get().product, self.product)
        self.assertEqual({m.product for m in backorder.moves.all()}, {zero, unentered})

    def test_done_quantity_outside_demand_is_refused(self):
        move = self.receipt((self.product, 10)).moves.get()
        for qty in (D("-1"), D("11")):
            with self.subTest(qty=qty):
                with self.assertRaises(ValidationError):
                    move.set_done_quantity(qty)

    def test_lines_above_demand_roll_back_validation(self):
        self.stock_up(20)
        picking = self.delivery(10)
        StockMoveLine.objects.create(move=picking.moves.get(), quantity=D("1"))
        with self.assertRaises(ValidationError):
            picking.validate()
        self.assertEqual(self.on_hand(location=self.stock), D("20"))


# ------------------------------------------------------------------ chained moves
class ChainTests(FlowTestCase):

    def setUp(self):
        super().setUp()
        self.wh = WarehouseFactory.create(company=self.company, delivery_steps="pick_ship")

    def chain(self, qty=10, stock=10, propagate_cancel=False):
        if stock:
            self.stock_up(stock, location=self.wh.lot_stock)
        pick = StockPickingFactory.create(warehouse=self.wh, kind="pick", moves=[(self.product, qty)])
        ship = StockPickingFactory.create(warehouse=self.wh, kind="delivery", moves=[(self.product, qty)])
        pick_move, ship_move = pick.moves.get(), ship.moves.get()
        pick_move.propagate_cancel = propagate_cancel
        pick_move.save(update_fields=["propagate_cancel"])
        pick_move.move_dest_ids.add(ship_move)
        pick.action_confirm()
        ship.action_confirm()
        pick.action_assign()
        ship_move.refresh_from_db()
        return pick, ship, ship_move

    def test_ship_waits_and_cannot_be_validated_first(self):
        _, ship, ship_move = self.chain()
        self.assertEqual(ship_move.status, MS.WAITING)
        with self.assertRaises(ValidationError):
            ship.validate()

    def test_validating_pick_reserves_ship(self):
        pick, _, ship_move = self.chain()
        pick.validate()
        ship_move.refresh_from_db()
        self.assertEqual(ship_move.status, MS.ASSIGNED)
        self.assertEqual(self.reserved(self.wh.wh_output_stock_loc), D("10"))

    def test_partial_pick_reserves_only_what_arrived(self):
        for choice in (True, False):
            with self.subTest(create_backorder=choice):
                self.product = ProductFactory.create(company=self.company)
                # Unrelated stock in Output must not be taken by the chained ship.
                self.stock_up(50, location=self.wh.wh_output_stock_loc)
                pick, _, ship_move = self.chain(qty=10, stock=6)
                backorder = pick.validate(create_backorder=choice)
                ship_move.refresh_from_db()
                self.assertEqual(ship_move.status, MS.PARTIALLY_AVAILABLE)
                self.assertEqual(self.line_total(ship_move), D("6"))
                self.assertEqual(ship_move.quantity, D("10"))
                if choice:
                    self.assertIn(ship_move, backorder.moves.get().move_dest_ids.all())

    def test_waiting_line_goes_to_backorder(self):
        other = ProductFactory.create(company=self.company)
        self.stock_up(5, location=self.wh.wh_output_stock_loc, product=other)
        pick = StockPickingFactory.create(warehouse=self.wh, kind="pick", moves=[(self.product, 5)])
        ship = StockPickingFactory.create(
            warehouse=self.wh, kind="delivery", moves=[(self.product, 5), (other, 5)])
        pick.moves.get().move_dest_ids.add(ship.moves.get(product=self.product))
        pick.action_confirm()
        ship.action_assign()

        backorder = ship.validate(create_backorder=True)

        self.assertEqual(backorder.moves.get().status, MS.WAITING)
        self.assertEqual(backorder.status, S.WAITING)

    def test_no_backorder_refuses_to_drop_a_waiting_line(self):
        other = ProductFactory.create(company=self.company)
        self.stock_up(5, location=self.wh.wh_output_stock_loc, product=other)
        pick = StockPickingFactory.create(warehouse=self.wh, kind="pick", moves=[(self.product, 5)])
        ship = StockPickingFactory.create(
            warehouse=self.wh, kind="delivery", moves=[(self.product, 5), (other, 5)])
        pick.moves.get().move_dest_ids.add(ship.moves.get(product=self.product))
        pick.action_confirm()
        ship.action_assign()
        with self.assertRaises(ValidationError):
            ship.validate(create_backorder=False)

    def test_cancel_propagates_when_flag_is_set(self):
        pick, ship, _ = self.chain(propagate_cancel=True)
        pick.cancel()
        ship.refresh_from_db()
        self.assertEqual(ship.status, S.CANCELLED)
        self.assertEqual(self.reserved(self.wh.lot_stock), D("0"))

    @expectedFailure  # KNOWN GAP: StockMove.cancel() ignores propagate_cancel
    def test_cancel_does_not_propagate_without_flag(self):
        pick, _, ship_move = self.chain(propagate_cancel=False)
        pick.cancel()
        ship_move.refresh_from_db()
        self.assertEqual(ship_move.status, MS.CONFIRMED)


# ------------------------------------------------------------------ cancellation
class CancellationTests(FlowTestCase):

    def test_cancel_releases_reservation(self):
        self.stock_up(5)
        picking = self.delivery(5)
        picking.cancel()
        self.assertEqual(self.reserved(), D("0"))
        self.assertEqual(self.on_hand(location=self.stock), D("5"))
        self.assertFalse(StockMoveLine.objects.filter(move__picking=picking).exists())

    def test_cancelling_backorder_keeps_original_done(self):
        self.stock_up(3)
        picking = self.delivery(5)
        backorder = picking.validate(create_backorder=True)
        backorder.cancel()
        picking.refresh_from_db()
        self.assertEqual(picking.status, S.COMPLETED)
        self.assertEqual(backorder.status, S.CANCELLED)
        self.assertFalse(picking.has_backorder)

    def test_cancelled_picking_cannot_be_validated(self):
        picking = self.delivery(5, state="confirmed")
        picking.cancel()
        picking.refresh_from_db()
        with self.assertRaises(ValidationError):
            picking.validate(create_backorder=True)

    def test_completed_move_cannot_be_cancelled(self):
        self.stock_up(5)
        picking = self.delivery(5)
        picking.validate()
        with self.assertRaises(ValidationError):
            picking.moves.get().cancel()


# ------------------------------------------------------------------ split
class SplitTests(FlowTestCase):

    def test_split_divides_demand_and_keeps_links(self):
        move = self.delivery(10, state="confirmed").moves.get()
        new = move._split(D("4"))
        self.assertEqual((move.quantity, new.quantity), (D("6"), D("4")))
        self.assertEqual(new.status, MS.CONFIRMED)
        self.assertEqual(new.picking_id, move.picking_id)
        self.assertEqual(new.product_uom, move.product_uom)
        self.assertFalse(new.lines.exists())

    def test_split_of_zero_does_nothing(self):
        move = self.delivery(10, state="confirmed").moves.get()
        self.assertIsNone(move._split(D("0")))
        self.assertEqual(move.quantity, D("10"))


# ------------------------------------------------------------------ allocation
class AllocationTests(FlowTestCase):

    def move(self, qty):
        return self.delivery(qty, state="confirmed").moves.get()

    def test_shortage_is_reported(self):
        self.stock_up(3)
        result = allocate_stock_move(self.move(5))
        self.assertEqual(result.shortage, D("2"))
        self.assertEqual(self.reserved(), D("3"))

    def test_all_or_nothing_reserves_nothing(self):
        self.stock_up(3)
        move = self.move(5)
        with self.assertRaises(ValidationError):
            allocate_stock_move(move, allow_partial=False)
        self.assertEqual(self.reserved(), D("0"))
        self.assertFalse(move.lines.exists())

    def test_reallocating_does_not_double_reserve(self):
        self.stock_up(10)
        move = self.move(5)
        allocate_stock_move(move)
        allocate_stock_move(move)
        self.assertEqual(self.reserved(), D("5"))
        self.assertEqual(self.line_total(move), D("5"))

    def test_second_delivery_cannot_take_reserved_stock(self):
        self.stock_up(5)
        self.delivery(4)
        second = self.delivery(4)
        self.assertEqual(self.line_total(second.moves.get()), D("1"))
        self.assertEqual(self.reserved(), D("5"))

    def test_fifo_takes_oldest_bin_first(self):
        self.stock.removal_strategy = StockLocation.RemovalStrategy.FIFO
        self.stock.save()
        old_bin = get_bin(self.warehouse, name="Old")
        new_bin = get_bin(self.warehouse, name="New")
        now = timezone.now()
        for location, received in ((new_bin, now), (old_bin, now - timedelta(days=30))):
            quant = self.stock_up(5, location=location)
            StockQuant.objects.filter(pk=quant.pk).update(in_date=received)
        move = self.move(7)
        allocate_stock_move(move)
        taken = {line.source_location: line.quantity for line in move.lines.all()}
        self.assertEqual(taken, {old_bin: D("5"), new_bin: D("2")})


# ------------------------------------------------------------------ planning (no database)
def quant(pk, qty, reserved=0, package_id=None, packaging_id=None):
    return SimpleNamespace(
        pk=pk, quantity=D(qty), reserved_quantity=D(reserved), product_id=1, location_id=1,
        package_id=package_id, package=SimpleNamespace(packaging_id=packaging_id),
        in_date=None, lot_id=None, lot=None)


class BuildPlanTests(SimpleTestCase):

    def plan(self, rows, demand, **kwargs):
        options = dict(rows=rows, candidate_ids={q.pk for q in rows}, demand=D(demand),
                       tracking="none", strategy="fifo", product_id=1)
        options.update(kwargs)
        plan, remaining, broke = build_plan(**options)
        return [(q.pk, amount) for q, amount, _ in plan], remaining, broke

    def test_reserved_stock_is_skipped(self):
        self.assertEqual(self.plan([quant(1, 5, reserved=5), quant(2, 5, reserved=2)], 5),
                         ([(2, D("3"))], D("2"), False))

    def test_loose_stock_is_used_before_packages(self):
        rows = [quant(1, 25, package_id=7), quant(2, 4)]
        self.assertEqual(self.plan(rows, 6), ([(2, D("4")), (1, D("2"))], D("0"), True))

    def test_serial_tracking_takes_one_per_line(self):
        rows = [quant(1, 1), quant(2, 1), quant(3, 1)]
        self.assertEqual(self.plan(rows, 2, tracking="serial"),
                         ([(1, D("1")), (2, D("1"))], D("0"), False))

    def test_packaged_demand_never_uses_loose_stock_by_default(self):
        rows = [quant(1, 25, package_id=7, packaging_id=3), quant(2, 100)]
        options = dict(packaging_id=3, packaging_qty=D("25"))
        self.assertEqual(self.plan(rows, 30, **options), ([(1, D("25"))], D("5"), False))
        self.assertEqual(self.plan(rows, 30, allow_break=True, **options),
                         ([(1, D("25")), (2, D("5"))], D("0"), False))

    def test_opened_package_is_not_counted_as_sealed(self):
        rows = [quant(1, 20, package_id=7, packaging_id=3)]
        self.assertEqual(self.plan(rows, 25, packaging_id=3, packaging_qty=D("25")),
                         ([], D("25"), False))