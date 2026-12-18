
from decimal import Decimal

from django.core.exceptions import ValidationError

from accounting.models import AccountMove
from accounting.services.account_resolver import resolve_account, Role

from inventory.models import StockQuant, StockMove
from inventory.services.adjustments_and_transfers.adjust_or_transfers_service import (
    adjust_stock,
    transfer_stock,
)

from tests.base.test_cases import CompanyTestCase
from tests.factories.product_factory import ProductFactory
from tests.factories.stock_helpers import get_warehouse
from tests.factories.stock_quant_factory import StockQuantFactory
from tests.factories.warehouse_factory import WarehouseFactory


class StockQuantCreationTests(CompanyTestCase):

    def setUp(self):
        super().setUp()

        self.warehouse = get_warehouse(self.company)
        self.product = ProductFactory.create(company=self.company)

    def test_create_quant_with_initial_quantity(self):
        quant = StockQuantFactory.create(
            product=self.product,
            location=self.warehouse.lot_stock,
            quantity=Decimal("10.00"),
        )

        self.assertIsNotNone(quant.pk)
        self.assertEqual(quant.product, self.product)
        self.assertEqual(quant.location, self.warehouse.lot_stock)
        self.assertEqual(quant.quantity, Decimal("10.00"))

    def test_creating_same_quant_adds_quantity(self):
        StockQuantFactory.create(
            product=self.product,
            location=self.warehouse.lot_stock,
            quantity=Decimal("10.00"),
        )

        quant = StockQuantFactory.create(
            product=self.product,
            location=self.warehouse.lot_stock,
            quantity=Decimal("5.00"),
        )

        self.assertEqual(quant.quantity, Decimal("15.00"))

    def test_quant_uses_company_from_location(self):
        quant = StockQuantFactory.create(
            product=self.product,
            location=self.warehouse.lot_stock,
            quantity=Decimal("5.00"),
        )

        self.assertEqual(quant.company_id, self.company.pk)

    def test_quant_can_have_reserved_quantity(self):
        quant = StockQuantFactory.create(
            product=self.product,
            location=self.warehouse.lot_stock,
            quantity=Decimal("10.00"),
            reserved_quantity=Decimal("3.00"),
        )

        self.assertEqual(
            quant.reserved_quantity,
            Decimal("3.00"),
        )


class StockAdjustmentServiceTests(CompanyTestCase):

    def setUp(self):
        super().setUp()

        self.warehouse = get_warehouse(self.company)
        self.product = ProductFactory.create(company=self.company)


        self.quant = StockQuantFactory.create(
            product=self.product,
            location=self.warehouse.lot_stock,
            quantity=Decimal("10.00"),
        )

    def test_adjust_stock_down_to_physical_count(self):
        picking = adjust_stock(
            quant=self.quant,
            counted_quantity=Decimal("8.00"),
            user=self.user,
            reason="Physical stock count",
            expected_quantity=Decimal("10.00"),
        )

        self.quant.refresh_from_db()

        self.assertIsNotNone(picking)
        self.assertEqual(self.quant.quantity, Decimal("8.00"))

    def test_adjust_stock_up_to_physical_count(self):
        picking = adjust_stock(
            quant=self.quant,
            counted_quantity=Decimal("15.00"),
            user=self.user,
            reason="Stock found during audit",
            expected_quantity=Decimal("10.00"),
        )

        self.quant.refresh_from_db()

        self.assertIsNotNone(picking)
        self.assertEqual(self.quant.quantity, Decimal("15.00"))

    def test_adjust_stock_with_no_difference(self):
        picking = adjust_stock(
            quant=self.quant,
            counted_quantity=Decimal("10.00"),
            user=self.user,
            reason="Physical stock count",
            expected_quantity=Decimal("10.00"),
        )

        self.quant.refresh_from_db()

        self.assertIsNone(picking)
        self.assertEqual(self.quant.quantity, Decimal("10.00"))

    def test_adjust_stock_corrects_negative_system_quantity(self):
        # A negative system quantity is allowed in this inventory workflow.
        self.quant.quantity = Decimal("-3.00")
        self.quant.save(update_fields=["quantity"])

        picking = adjust_stock(
            quant=self.quant,
            counted_quantity=Decimal("5.00"),
            user=self.user,
            reason="Physical stock reconciliation",
            expected_quantity=Decimal("-3.00"),
        )

        self.quant.refresh_from_db()

        self.assertIsNotNone(picking)
        self.assertEqual(self.quant.quantity, Decimal("5.00"))

    def test_adjustment_rejects_stale_expected_quantity(self):
        with self.assertRaises(ValidationError):
            adjust_stock(
                quant=self.quant,
                counted_quantity=Decimal("8.00"),
                user=self.user,
                reason="Physical stock count",
                expected_quantity=Decimal("7.00"),
            )

        self.quant.refresh_from_db()

        self.assertEqual(self.quant.quantity, Decimal("10.00"))


class StockAdjustmentAccountingTests(CompanyTestCase):
    """
    Tests the complete physical adjustment -> stock valuation
    -> accounting posting workflow.

    These tests require CompanyFactory provisioning to configure
    the inventory journal, accounting period, and chart accounts.
    """

    def setUp(self):
        super().setUp()

        self.warehouse = get_warehouse(self.company)
        self.location = self.warehouse.lot_stock

        self.product = ProductFactory.create(company=self.company)

        self.product.inventory_valuation = "automated"
        self.product.save(
            update_fields=["inventory_valuation"]
        )

        self.quant = StockQuantFactory.create(
            product=self.product,
            location=self.location,
            quantity=Decimal("10.00"),
        )

        self.inventory_account = resolve_account(
            Role.INVENTORY,
            company=self.company,
            product=self.product,
        )

    def assert_adjustment_entry(
        self,
        picking,
        *,
        amount,
        offset_role,
        inventory_debit,
        inventory_credit,
        offset_debit,
        offset_credit,
    ):
        picking.refresh_from_db()

        accounting_move = picking.account_move

        self.assertIsNotNone(accounting_move)

        accounting_move.refresh_from_db()

        self.assertEqual(
            accounting_move.move_type,
            AccountMove.MoveType.ENTRY,
        )
        self.assertEqual(
            accounting_move.state,
            AccountMove.State.POSTED,
        )
        self.assertEqual(accounting_move.company, self.company)
        self.assertEqual(accounting_move.currency, self.company.currency)
        self.assertEqual(accounting_move.posted_by, self.user)
        self.assertIsNotNone(accounting_move.posted_at)

        self.assertEqual(
            accounting_move.amount_total,
            amount,
        )

        self.assertTrue(accounting_move.is_balanced())
        self.assertEqual(accounting_move.total_debit, amount)
        self.assertEqual(accounting_move.total_credit, amount)

        offset_account = resolve_account(
            offset_role,
            company=self.company,
        )

        self.assert_account_group(
            self.inventory_account,
            "ASSET",
        )

        expected_offset_group = {
            Role.ADJUSTMENT_GAIN: "INCOME",
            Role.ADJUSTMENT_EXPENSE: "EXPENSE",
        }[offset_role]

        self.assert_account_group(
            offset_account,
            expected_offset_group,
        )

        inventory_line = accounting_move.lines.get(
            account=self.inventory_account,
        )
        offset_line = accounting_move.lines.get(
            account=offset_account,
        )

        self.assertEqual(inventory_line.debit, inventory_debit)
        self.assertEqual(inventory_line.credit, inventory_credit)

        self.assertEqual(offset_line.debit, offset_debit)
        self.assertEqual(offset_line.credit, offset_credit)

        # Verify the picking is the accounting entry's origin.
        self.assertEqual(
            accounting_move.origin_type,
            "stock_picking",
        )
        self.assertEqual(
            accounting_move.origin_id,
            picking.pk,
        )
        self.assertEqual(
            accounting_move.ref,
            picking.name,
        )

        # The inventory line must point to the actual stock move.
        stock_move = StockMove.objects.get(picking=picking)

        self.assertEqual(
            inventory_line.stock_move,
            stock_move,
        )

        return accounting_move

    def test_inventory_gain_posts_balanced_entry(self):
        picking = adjust_stock(
            quant=self.quant,
            counted_quantity=Decimal("15.00"),
            user=self.user,
            reason="Stock found during audit",
            expected_quantity=Decimal("10.00"),
        )

        self.quant.refresh_from_db()

        self.assertEqual(
            self.quant.quantity,
            Decimal("15.00"),
        )

        self.assertIsNotNone(picking)

        self.assert_adjustment_entry(
            picking,
            offset_role=Role.ADJUSTMENT_GAIN,
            inventory_credit=Decimal("0.00"),
            offset_debit=Decimal("0.00"),
            amount=Decimal("125.00"),
            inventory_debit=Decimal("125.00"),
            offset_credit=Decimal("125.00"),
        )

    def test_inventory_loss_posts_balanced_entry(self):
        picking = adjust_stock(
            quant=self.quant,
            counted_quantity=Decimal("8.00"),
            user=self.user,
            reason="Stock shrinkage",
            expected_quantity=Decimal("10.00"),
        )

        self.quant.refresh_from_db()

        self.assertEqual(
            self.quant.quantity,
            Decimal("8.00"),
        )

        self.assertIsNotNone(picking)

        self.assert_adjustment_entry(
            picking,
            offset_role=Role.ADJUSTMENT_EXPENSE,
            inventory_debit=Decimal("0.00"),
            offset_credit=Decimal("0.00"),
            amount=Decimal("50.00"),
            inventory_credit=Decimal("50.00"),
            offset_debit=Decimal("50.00"),
        )

    def test_no_difference_creates_no_accounting_entry(self):
        picking = adjust_stock(
            quant=self.quant,
            counted_quantity=Decimal("10.00"),
            user=self.user,
            reason="Physical stock count",
            expected_quantity=Decimal("10.00"),
        )

        self.quant.refresh_from_db()

        self.assertIsNone(picking)
        self.assertEqual(
            self.quant.quantity,
            Decimal("10.00"),
        )

    def test_accounting_entry_uses_actual_move_valuation(self):
        """
        The accounting entry must use the valuation generated
        during stock move validation, not independently calculate
        its value from the current product cost.
        """

        picking = adjust_stock(
            quant=self.quant,
            counted_quantity=Decimal("15.00"),
            user=self.user,
            reason="Physical stock count",
            expected_quantity=Decimal("10.00"),
        )

        stock_move = StockMove.objects.get(picking=picking)

        inventory_line = picking.account_move.lines.get(
            account=self.inventory_account,
        )

        self.assertEqual(
            inventory_line.stock_move,
            stock_move,
        )

        self.assertEqual(
            picking.account_move.amount_total,
            inventory_line.debit + inventory_line.credit,
        )

        self.assertTrue(picking.account_move.is_balanced())

    def test_accounting_failure_rolls_back_stock_adjustment(self):
        """
        If the accounting service cannot post the adjustment,
        the outer adjust_stock transaction must roll back the
        stock picking, stock movement, and quant change.
        """

        from unittest.mock import patch

        with patch(
            "inventory.services.adjustments_and_transfers.adjust_or_transfers_service.inventory_adjustment_service",
            side_effect=ValidationError("Simulated accounting failure"),
        ):
            with self.assertRaises(ValidationError):
                adjust_stock(
                    quant=self.quant,
                    counted_quantity=Decimal("15.00"),
                    user=self.user,
                    reason="Accounting rollback test",
                    expected_quantity=Decimal("10.00"),
                )

        self.quant.refresh_from_db()

        self.assertEqual(
            self.quant.quantity,
            Decimal("10.00"),
        )

    def assert_account_group(self, account, expected_group):
        self.assertEqual(
            account.account_type.internal_group,
            expected_group,
            msg=(
                f"Account {account.code} - {account.name} "
                f"should belong to {expected_group}, "
                f"not {account.account_type.internal_group}."
            ),
        )

    def assert_resolved_account(self, role, expected_account, product=None):
        resolved = resolve_account(
            role,
            company=self.company,
            product=product,
        )

        self.assertEqual(
            resolved.pk,
            expected_account.pk,
            msg=f"{role.value} resolved to the wrong account.",
        )

    def test_adjustment_roles_resolve_configured_accounts(self):
        gain_account = resolve_account(
            Role.ADJUSTMENT_GAIN,
            company=self.company,
        )

        expense_account = resolve_account(
            Role.ADJUSTMENT_EXPENSE,
            company=self.company,
        )

        inventory_account = resolve_account(
            Role.INVENTORY,
            company=self.company,
            product=self.product,
        )

        self.assert_resolved_account(
            Role.INVENTORY,
            self.inventory_account,
            product=self.product,
        )

        self.assert_resolved_account(
            Role.ADJUSTMENT_GAIN,
            gain_account,
        )

        self.assert_resolved_account(
            Role.ADJUSTMENT_EXPENSE,
            expense_account,
        )

        self.assert_account_group(inventory_account, "ASSET")
        self.assert_account_group(gain_account, "INCOME")
        self.assert_account_group(expense_account, "EXPENSE")


class StockRelocationServiceTests(CompanyTestCase):

    def setUp(self):
        super().setUp()

        self.source_warehouse = get_warehouse(self.company)
        self.destination_warehouse = WarehouseFactory.create(
            company=self.company,
        )

        self.source_location = self.source_warehouse.lot_stock
        self.destination_location = self.destination_warehouse.lot_stock

        self.product = ProductFactory.create(company=self.company)

        self.source_quant = StockQuantFactory.create(
            product=self.product,
            location=self.source_location,
            quantity=Decimal("10.00"),
        )

    def test_transfer_stock_between_internal_locations(self):
        transfer_stock(
            source_quant=self.source_quant,
            quantity=Decimal("4.00"),
            source_location=self.source_location,
            destination_location=self.destination_location,
            user=self.user,
            reason="Stock relocation",
        )

        self.source_quant.refresh_from_db()

        destination_quant = StockQuant.objects.get(
            product=self.product,
            location=self.destination_location,
            lot=None,
            package=None,
        )

        self.assertEqual(
            self.source_quant.quantity,
            Decimal("6.00"),
        )

        self.assertEqual(
            destination_quant.quantity,
            Decimal("4.00"),
        )

    def test_transfer_preserves_total_quantity(self):
        transfer_stock(
            source_quant=self.source_quant,
            quantity=Decimal("4.00"),
            source_location=self.source_location,
            destination_location=self.destination_location,
            user=self.user,
            reason="Stock relocation",
        )

        self.source_quant.refresh_from_db()

        destination_quant = StockQuant.objects.get(
            product=self.product,
            location=self.destination_location,
            lot=None,
            package=None,
        )

        total = (
            self.source_quant.quantity
            + destination_quant.quantity
        )

        self.assertEqual(total, Decimal("10.00"))

    def test_transfer_does_not_change_other_product_stock(self):
        other_product = ProductFactory.create(company=self.company)

        other_quant = StockQuantFactory.create(
            product=other_product,
            location=self.source_location,
            quantity=Decimal("7.00"),
        )

        transfer_stock(
            source_quant=self.source_quant,
            quantity=Decimal("4.00"),
            source_location=self.source_location,
            destination_location=self.destination_location,
            user=self.user,
            reason="Stock relocation",
        )

        other_quant.refresh_from_db()

        self.assertEqual(
            other_quant.quantity,
            Decimal("7.00"),
        )
