"""
Tests for OpeningStockService + create_opening_stock_account_move.

Product state (cost, price, costing method, valuation) is set with queryset .update() so the tests
do not depend on ProductFactory's keyword arguments and bypass Product.save() validation on purpose.

Adjust the two import paths marked  # ADJUST  to where the service lives in your project.
"""
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError

from accounting.models import AccountMove
from accounting.services.account_resolver import Role, resolve_account
from inventory.models import (
    Product, ProductCosting, ProductPrice, StockQuant, StockValuationLayer)
from inventory.services.opening_stock.opening_stock_service import OpeningStockService  # ADJUST
from tests.base.test_cases import CompanyTestCase
from tests.factories.product_factory import ProductFactory
from tests.factories.stock_helpers import get_warehouse
from tests.factories.warehouse_factory import WarehouseFactory

D = Decimal
SERVICE_MODULE = "inventory.services.opening_stock.opening_stock_service"  # ADJUST


class OpeningStockBase(CompanyTestCase):

    def setUp(self):
        super().setUp()
        self.warehouse = get_warehouse(self.company)
        self.location = self.warehouse.lot_stock

    def make_product(self, *, cost=None, price="100.00", method="average",
                     valuation="automated", **extra):
        product = ProductFactory.create(company=self.company)
        Product.objects.filter(pk=product.pk).update(
            product_cost=None if cost is None else D(str(cost)),
            default_price=D(price), costing_method=method,
            inventory_valuation=valuation, **extra)
        product.refresh_from_db()
        # start from a clean slate whatever the factory did
        StockQuant.objects.filter(product=product).delete()
        return product

    def row(self, product, qty="10", cost="20", location=None, lot=None):
        return {"product": product, "location": location or self.location, "lot": lot,
                "counted_quantity": D(qty), "opening_cost": D(cost)}

    def run_opening(self, *rows):
        return OpeningStockService(self.company, self.user, list(rows)).complete_opening_stock()

    def assertNothingWritten(self, product):
        self.assertFalse(StockQuant.objects.filter(product=product).exists())
        self.assertFalse(AccountMove.objects.filter(origin_type="opening_stock").exists())


class OpeningStockHappyPathTests(OpeningStockBase):

    def test_creates_quant_and_sets_cost(self):
        product = self.make_product()
        result = self.run_opening(self.row(product, "10", "20"))

        quant = StockQuant.objects.get(product=product, location=self.location)
        product.refresh_from_db()
        self.assertEqual(quant.quantity, D("10"))
        self.assertEqual(quant.company_id, self.company.pk)
        self.assertEqual(product.product_cost, D("20"))
        self.assertEqual(result["quants"], [quant])

    def test_posts_one_balanced_entry(self):
        product = self.make_product()
        result = self.run_opening(self.row(product, "10", "20"))
        move = result["move"]

        self.assertEqual(AccountMove.objects.filter(origin_type="opening_stock").count(), 1)
        self.assertEqual(move.move_type, AccountMove.MoveType.ENTRY)
        self.assertEqual(move.state, AccountMove.State.POSTED)
        self.assertEqual(move.posted_by, self.user)
        self.assertTrue(move.is_balanced())
        self.assertEqual(move.amount_total, D("200.00"))

        inventory = resolve_account(Role.INVENTORY, company=self.company, product=product)
        equity = resolve_account(Role.OPENING_BALANCE_EQUITY, company=self.company)
        self.assertEqual(move.lines.get(account=inventory).debit, D("200.00"))
        self.assertEqual(move.lines.get(account=equity).credit, D("200.00"))

    def test_inventory_line_is_tagged_with_the_quant(self):
        product = self.make_product()
        result = self.run_opening(self.row(product))
        inventory = resolve_account(Role.INVENTORY, company=self.company, product=product)
        self.assertEqual(result["move"].lines.get(account=inventory).quant, result["quants"][0])

    def test_one_debit_line_per_quant_one_credit_total(self):
        product = self.make_product()
        second = WarehouseFactory.create(company=self.company).lot_stock
        result = self.run_opening(self.row(product, "4", "20"),
                                  self.row(product, "6", "20", location=second))
        move = result["move"]
        self.assertEqual(move.lines.filter(debit__gt=0).count(), 2)
        self.assertEqual(move.lines.filter(credit__gt=0).count(), 1)
        self.assertEqual(move.amount_total, D("200.00"))

    def test_decimal_values_round_to_cents(self):
        product = self.make_product()
        result = self.run_opening(self.row(product, "3", "10.3333"))
        self.assertEqual(result["move"].amount_total, D("31.00"))   # 30.9999 -> 31.00
        self.assertTrue(result["move"].is_balanced())


class OpeningStockNoDoublePostingTests(OpeningStockBase):

    def test_setting_cost_posts_no_revaluation(self):
        product = self.make_product(cost="15")
        self.run_opening(self.row(product, "10", "20"))
        self.assertFalse(ProductCosting.objects.filter(product=product)
                         .exclude(revaluation_amount=0).exists())
        self.assertFalse(AccountMove.objects.filter(origin_type="product_revaluation").exists())
        self.assertEqual(AccountMove.objects.filter(origin_type="opening_stock").count(), 1)

    def test_running_it_twice_is_refused(self):
        product = self.make_product()
        self.run_opening(self.row(product))
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(product))
        self.assertEqual(AccountMove.objects.filter(origin_type="opening_stock").count(), 1)
        self.assertEqual(StockQuant.objects.get(product=product).quantity, D("10"))


class OpeningStockInitialCostScenarioTests(OpeningStockBase):

    def test_opening_cost_differs_from_initial_cost(self):
        product = self.make_product(cost="15")
        self.run_opening(self.row(product, "10", "20"))
        product.refresh_from_db()
        self.assertEqual(product.product_cost, D("20"))
        history = ProductCosting.objects.get(product=product)
        self.assertEqual((history.old_cost, history.new_cost), (D("15"), D("20")))
        self.assertEqual(history.revaluation_amount, D("0"))

    def test_opening_cost_equal_to_initial_cost_does_not_raise(self):
        product = self.make_product(cost="20")
        self.run_opening(self.row(product, "10", "20"))
        product.refresh_from_db()
        self.assertEqual(product.product_cost, D("20"))
        self.assertFalse(ProductCosting.objects.filter(product=product).exists())
        self.assertEqual(AccountMove.objects.get(origin_type="opening_stock").amount_total, D("200.00"))

    def test_product_without_any_cost(self):
        product = self.make_product(cost=None)
        self.run_opening(self.row(product, "5", "20"))
        product.refresh_from_db()
        self.assertEqual(product.product_cost, D("20"))

    def test_cost_changed_manually_before_opening(self):
        from inventory.services.cost_and_valuation.change_product_cost import change_product_cost
        product = self.make_product(cost="15")
        change_product_cost(product.pk, D("18"), "Manual fix", user=self.user)   # no stock -> no entry
        self.assertFalse(AccountMove.objects.exists() and
                         AccountMove.objects.filter(origin_type="product_revaluation").exists())
        self.run_opening(self.row(product, "10", "20"))
        product.refresh_from_db()
        self.assertEqual(product.product_cost, D("20"))
        self.assertEqual(ProductCosting.objects.filter(product=product).count(), 2)

    def test_cost_change_after_opening_posts_a_real_revaluation(self):
        from inventory.services.cost_and_valuation.change_product_cost import change_product_cost
        product = self.make_product()
        self.run_opening(self.row(product, "10", "20"))
        costing = change_product_cost(product.pk, D("25"), "Supplier increase", user=self.user)
        self.assertEqual(costing.revaluation_amount, D("50.00"))
        self.assertIsNotNone(costing.account_move)


class OpeningStockPriceRuleTests(OpeningStockBase):

    def test_cost_equal_to_price_rejected(self):
        product = self.make_product(price="20")
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(product, "10", "20"))
        self.assertNothingWritten(product)

    def test_cost_above_price_rejected(self):
        product = self.make_product(price="20")
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(product, "10", "25"))
        self.assertNothingWritten(product)

    def test_price_lowered_below_unchanged_cost_is_still_caught(self):
        # cost already equals the opening cost, so change_product_cost would be skipped;
        # the preflight must still reject it.
        product = self.make_product(cost="20", price="15")
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(product, "10", "20"))
        self.assertNothingWritten(product)

    def test_promotional_price_below_cost_rejected(self):
        from django.utils import timezone
        product = self.make_product(price="100")
        ProductPrice.objects.create(product=product, price=D("18"), start_date=timezone.localdate())
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(product, "10", "20"))
        self.assertNothingWritten(product)

    def test_all_price_errors_are_reported_together(self):
        a, b = self.make_product(price="10"), self.make_product(price="10")
        with self.assertRaises(ValidationError) as ctx:
            self.run_opening(self.row(a, "1", "20"), self.row(b, "1", "20"))
        self.assertGreaterEqual(len(ctx.exception.messages), 2)


class OpeningStockValidationTests(OpeningStockBase):

    def test_empty_rows_rejected(self):
        with self.assertRaises(ValidationError):
            self.run_opening()

    def test_zero_and_negative_quantity_rejected(self):
        product = self.make_product()
        for qty in ("0", "-1"):
            with self.subTest(qty=qty), self.assertRaises(ValidationError):
                self.run_opening(self.row(product, qty, "20"))
        self.assertNothingWritten(product)

    def test_zero_cost_rejected(self):
        product = self.make_product()
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(product, "10", "0"))
        self.assertNothingWritten(product)

    def test_duplicate_product_location_lot_rejected(self):
        product = self.make_product()
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(product), self.row(product))
        self.assertNothingWritten(product)

    def test_inconsistent_cost_across_rows_rejected(self):
        product = self.make_product()
        second = WarehouseFactory.create(company=self.company).lot_stock
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(product, "5", "20"),
                             self.row(product, "5", "22", location=second))
        self.assertNothingWritten(product)
        product.refresh_from_db()
        self.assertIsNone(product.product_cost)          # nothing was half-applied

    def test_existing_stock_blocks_opening(self):
        product = self.make_product()
        StockQuant.apply(product.pk, self.location, D("3"))
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(product, "10", "20", location=WarehouseFactory.create(
                company=self.company).lot_stock))
        self.assertFalse(AccountMove.objects.filter(origin_type="opening_stock").exists())

    def test_other_company_product_rejected(self):
        other_user = type(self.user).objects.create_user(
            email="other@example.com", password="TestPassword123!")
        from tests.factories.company_factory import CompanyFactory
        other_company = CompanyFactory.create(user=other_user)
        foreign = ProductFactory.create(company=other_company)
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(foreign))


class OpeningStockValuationModeTests(OpeningStockBase):

    def test_manual_valuation_records_stock_and_cost_but_no_entry(self):
        product = self.make_product(valuation="manual")
        result = self.run_opening(self.row(product, "10", "20"))
        product.refresh_from_db()
        self.assertEqual(StockQuant.objects.get(product=product).quantity, D("10"))
        self.assertEqual(product.product_cost, D("20"))
        self.assertIsNone(result["move"])
        self.assertFalse(AccountMove.objects.filter(origin_type="opening_stock").exists())

    def test_mixed_manual_and_automated_posts_only_automated(self):
        auto, manual = self.make_product(), self.make_product(valuation="manual")
        result = self.run_opening(self.row(auto, "10", "20"), self.row(manual, "10", "30"))
        self.assertEqual(result["move"].amount_total, D("200.00"))

    def test_standard_cost_product(self):
        product = self.make_product(method="manual")
        self.run_opening(self.row(product, "10", "20"))
        product.refresh_from_db()
        self.assertEqual(product.product_cost, D("20"))


class OpeningStockAtomicityTests(OpeningStockBase):

    def test_accounting_failure_rolls_back_stock_and_cost(self):
        product = self.make_product(cost="15")
        with patch(f"{SERVICE_MODULE}.create_opening_stock_account_move",
                   side_effect=ValidationError("Simulated accounting failure")):
            with self.assertRaises(ValidationError):
                self.run_opening(self.row(product, "10", "20"))
        product.refresh_from_db()
        self.assertEqual(product.product_cost, D("15"))
        self.assertNothingWritten(product)
        self.assertEqual(ProductCosting.objects.filter(product=product).count(), 0)

    def test_failure_on_second_product_rolls_back_the_first(self):
        good, bad = self.make_product(), self.make_product(price="10")
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(good, "10", "20"), self.row(bad, "1", "20"))
        self.assertNothingWritten(good)


class OpeningStockFifoTests(OpeningStockBase):

    def test_fifo_opens_one_layer_per_quant(self):
        product = self.make_product(method="fifo")
        second = WarehouseFactory.create(company=self.company).lot_stock
        self.run_opening(self.row(product, "4", "20"), self.row(product, "6", "20", location=second))

        layers = StockValuationLayer.objects.filter(product=product)
        self.assertEqual(layers.count(), 2)
        self.assertEqual(sum(l.remaining_quantity for l in layers), D("10"))
        self.assertTrue(all(l.source_type == "ADJUSTMENT" for l in layers))
        quants = StockQuant.objects.filter(product=product)
        self.assertEqual(sum(q.quantity for q in quants), sum(l.remaining_quantity for l in layers))

    def test_fifo_layer_value_matches_journal_debit(self):
        product = self.make_product(method="fifo")
        result = self.run_opening(self.row(product, "10", "20"))
        layer = StockValuationLayer.objects.get(product=product)
        self.assertEqual(layer.remaining_value, result["move"].amount_total)

    def test_fifo_product_cost_follows_the_oldest_layer(self):
        product = self.make_product(method="fifo", cost="15")
        self.run_opening(self.row(product, "10", "20"))
        product.refresh_from_db()
        self.assertEqual(product.product_cost, D("20"))

    def test_fifo_initial_cost_alone_creates_no_layer(self):
        from inventory.services.cost_and_valuation.change_product_cost import change_product_cost
        product = self.make_product(method="fifo")
        change_product_cost(product.pk, D("20"), "Initial cost", user=self.user)
        self.assertFalse(StockValuationLayer.objects.filter(product=product).exists())
        product.refresh_from_db()
        self.assertEqual(product.product_cost, D("20"))

    def test_fifo_with_stale_open_layers_rejected(self):
        product = self.make_product(method="fifo", cost="20")
        StockValuationLayer.objects.create(
            product=product, company_id=self.company.pk, quantity=D("5"), remaining_quantity=D("5"),
            unit_cost=D("20"), source_type="ADJUSTMENT", reference="stale")
        with self.assertRaises(ValidationError):
            self.run_opening(self.row(product, "10", "20"))
        self.assertFalse(AccountMove.objects.filter(origin_type="opening_stock").exists())

    def test_switching_fifo_to_average_after_opening_reconciles(self):
        from inventory.services.cost_and_valuation.costing_method import change_costing_method
        product = self.make_product(method="fifo")
        self.run_opening(self.row(product, "10", "20"))
        product = change_costing_method(product.pk, "average", user=self.user)
        self.assertEqual(product.product_cost, D("20.0000"))