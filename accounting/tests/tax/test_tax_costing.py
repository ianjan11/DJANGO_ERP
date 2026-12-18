"""
Tests for tax-aware inventory costing.

These tests cover the boundary between the tax engine and inventory valuation:
- only non-recoverable purchase taxes are capitalised;
- purchase-line costs are expressed per storage-UoM unit;
- foreign-currency purchase costs are converted at the receipt date;
- estimated product cost is explicit;
- the public get_cost() API dispatches to the correct costing operation.

AVCO/FIFO layer calculation is intentionally not tested here. The updated
valuation service reads costs already recorded by inventory valuation; the
AVCO/FIFO algorithms belong in the inventory valuation tests.
"""
import unittest
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from core.services.tax_engine import TaxCalculatorService
from inventory.services.cost_and_valuation import valuation_and_costing_service as svc
from accounting.tests.tax.tax_fakes import fixed, group, pct


D = Decimal
COMPANY_CCY, USD = "TZS", "USD"


# --------------------------------------------------------------------------- #
# Test doubles
# --------------------------------------------------------------------------- #
class FakeUom:
    """factor = number of storage units represented by one unit of this UoM."""

    def __init__(self, factor=1):
        self.factor = D(str(factor))

    def convert_to(self, qty, to_uom):
        return D(str(qty)) * self.factor / to_uom.factor


UNIT = FakeUom(1)
DOZEN = FakeUom(12)


class FakePurchaseLine:
    def __init__(
        self,
        quantity,
        subtotal,
        taxes=(),
        uom=None,
        currency=COMPANY_CCY,
        pk=7,
    ):
        self.pk = pk
        self.quantity = D(str(quantity))
        self._subtotal = D(str(subtotal))
        self._taxes = list(taxes)
        if uom is not None:
            self.product_uom = uom
        self.purchase_order = SimpleNamespace(currency=currency)
        self.tax_use_seen = None

    def compute_taxes(self, tax_use=None):
        self.tax_use_seen = tax_use
        return TaxCalculatorService.calculate_line_taxes(
            self._subtotal,
            self.quantity,
            self._taxes,
            tax_use,
        )


def make_product(product_cost="50", costing_method="average"):
    return SimpleNamespace(
        product_cost=None if product_cost is None else D(str(product_cost)),
        costing_method=costing_method,
        uom=UNIT,
        company=SimpleNamespace(currency=COMPANY_CCY),
    )


def make_receipt(
    purchase_line,
    product=None,
    date_done=None,
    created_at=datetime(2026, 1, 5),
):
    return SimpleNamespace(
        product=product or make_product(),
        purchase_line=purchase_line,
        purchase_line_id=getattr(purchase_line, "pk", None),
        picking=SimpleNamespace(date_done=date_done) if date_done else None,
        created_at=created_at,
    )


VAT = lambda **kw: pct("18", "VAT", type_tax_use="PURCHASE", **kw)
DUTY = lambda **kw: pct(
    "5",
    "Duty",
    type_tax_use="PURCHASE",
    is_recoverable=False,
    **kw,
)


# --------------------------------------------------------------------------- #
# Non-recoverable purchase taxes
# --------------------------------------------------------------------------- #
class TestNonRecoverableTax(unittest.TestCase):

    def test_no_lines(self):
        self.assertEqual(svc._non_recoverable_tax({"lines": []}), D("0"))

    def test_missing_lines_key(self):
        self.assertEqual(svc._non_recoverable_tax({}), D("0"))

    def test_none_lines(self):
        self.assertEqual(svc._non_recoverable_tax({"lines": None}), D("0"))

    def test_recoverable_taxes_are_ignored(self):
        data = {
            "lines": [
                {"tax": pct("18"), "amount": D("18.00")},
            ]
        }
        self.assertEqual(svc._non_recoverable_tax(data), D("0"))

    def test_non_recoverable_taxes_are_summed(self):
        data = {
            "lines": [
                {"tax": pct("5", is_recoverable=False), "amount": D("5.00")},
                {"tax": pct("18"), "amount": D("18.00")},
                {"tax": pct("2", is_recoverable=False), "amount": D("2.50")},
            ]
        }
        self.assertEqual(svc._non_recoverable_tax(data), D("7.50"))

    def test_works_with_real_tax_engine_output(self):
        data = TaxCalculatorService.calculate_line_taxes(
            D("100"),
            D("1"),
            [VAT(), DUTY()],
            tax_use="PURCHASE",
        )
        self.assertEqual(svc._non_recoverable_tax(data), D("5.00"))


# --------------------------------------------------------------------------- #
# Purchase-line cost in purchase-order currency
# --------------------------------------------------------------------------- #
class TestReceiptUnitCostDocument(unittest.TestCase):

    def cost(self, line, **kwargs):
        return svc.get_receipt_unit_cost_document(make_receipt(line, **kwargs))

    def test_no_purchase_line_falls_back_to_product_cost(self):
        self.assertEqual(
            self.cost(None, product=make_product("42")),
            (D("42"), None),
        )

    def test_no_purchase_line_and_no_product_cost(self):
        self.assertEqual(
            self.cost(None, product=make_product(None)),
            (None, None),
        )

    def test_untaxed_line(self):
        result = self.cost(FakePurchaseLine(10, "1000"))
        self.assertEqual(result, (D("100"), COMPANY_CCY))

    def test_recoverable_vat_is_not_part_of_cost(self):
        result = self.cost(FakePurchaseLine(10, "1000", [VAT()]))
        self.assertEqual(result[0], D("100"))

    def test_non_recoverable_tax_is_added_to_cost(self):
        result = self.cost(FakePurchaseLine(10, "1000", [DUTY()]))
        self.assertEqual(result[0], D("105"))

    def test_mixed_taxes_only_non_recoverable_part_is_capitalised(self):
        result = self.cost(FakePurchaseLine(10, "1000", [VAT(), DUTY()]))
        self.assertEqual(result[0], D("105"))

    def test_mixed_group_only_non_recoverable_child_is_capitalised(self):
        taxes = group(
            "Import",
            [VAT(sequence=1), DUTY(sequence=2)],
            type_tax_use="PURCHASE",
        )
        result = self.cost(FakePurchaseLine(10, "1000", [taxes]))
        self.assertEqual(result[0], D("105"))

    def test_inclusive_recoverable_vat_is_removed_from_cost(self):
        # Supplier price is 118 per unit including 18% VAT.
        result = self.cost(
            FakePurchaseLine(10, "1180", [VAT(price_include=True)])
        )
        self.assertEqual(result[0], D("100"))

    def test_inclusive_non_recoverable_tax_remains_in_cost(self):
        result = self.cost(
            FakePurchaseLine(10, "1050", [DUTY(price_include=True)])
        )
        self.assertEqual(result[0], D("105"))

    def test_fixed_non_recoverable_levy_is_capitalised(self):
        levy = fixed(
            "2",
            "Levy",
            type_tax_use="PURCHASE",
            is_recoverable=False,
        )
        result = self.cost(FakePurchaseLine(10, "1000", [levy]))
        self.assertEqual(result[0], D("102"))

    def test_cost_is_per_storage_unit_when_purchase_uses_another_uom(self):
        # Two dozen are 24 storage units. Total untaxed price is 240.
        result = self.cost(FakePurchaseLine(2, "240", uom=DOZEN))
        self.assertEqual(result[0], D("10"))

    def test_defaults_to_storage_uom_when_line_has_no_uom(self):
        result = self.cost(FakePurchaseLine(4, "40"))
        self.assertEqual(result[0], D("10"))

    def test_returns_purchase_order_currency(self):
        result = self.cost(FakePurchaseLine(1, "10", currency=USD))
        self.assertEqual(result[1], USD)

    def test_taxes_are_computed_as_purchase_taxes(self):
        line = FakePurchaseLine(1, "100", [VAT()])
        self.cost(line)
        self.assertEqual(line.tax_use_seen, "PURCHASE")

    def test_sales_tax_on_purchase_line_is_rejected(self):
        line = FakePurchaseLine(
            1,
            "100",
            [pct("18", type_tax_use="SALE")],
        )
        with self.assertRaises(ValueError):
            self.cost(line)

    def test_zero_quantity_raises(self):
        with self.assertRaises(Exception):
            self.cost(FakePurchaseLine(0, "100"))

    def test_missing_tax_exclusive_base_raises(self):
        line = FakePurchaseLine(1, "100")
        line.compute_taxes = lambda tax_use=None: {
            "base": None,
            "lines": [],
        }
        with self.assertRaises(Exception):
            self.cost(line)


# --------------------------------------------------------------------------- #
# Purchase-line cost converted to company currency
# --------------------------------------------------------------------------- #
class TestReceiptUnitCostInCompanyCurrency(unittest.TestCase):

    def test_same_currency_is_not_converted(self):
        move = make_receipt(FakePurchaseLine(10, "1000"))
        with patch.object(svc, "_get_rate") as rate:
            result = svc.get_receipt_unit_cost(move)

        self.assertEqual(result, D("100"))
        rate.assert_not_called()

    def test_foreign_currency_uses_receipt_date(self):
        receipt_date = datetime(2026, 2, 1)
        move = make_receipt(
            FakePurchaseLine(10, "100", currency=USD),
            date_done=receipt_date,
        )
        with patch.object(svc, "_get_rate", return_value=D("2500")) as rate:
            result = svc.get_receipt_unit_cost(move)

        self.assertEqual(result, D("25000"))
        rate.assert_called_once_with(
            company=move.product.company,
            currency=USD,
            date=receipt_date,
        )

    def test_uses_move_creation_date_when_picking_date_is_missing(self):
        created_at = datetime(2026, 3, 3)
        move = make_receipt(
            FakePurchaseLine(1, "1", currency=USD),
            created_at=created_at,
        )
        with patch.object(svc, "_get_rate", return_value=D("2")) as rate:
            svc.get_receipt_unit_cost(move)

        self.assertEqual(rate.call_args.kwargs["date"], created_at)

    def test_non_recoverable_tax_is_converted_too(self):
        move = make_receipt(
            FakePurchaseLine(10, "100", [DUTY()], currency=USD)
        )
        with patch.object(svc, "_get_rate", return_value=D("2")):
            result = svc.get_receipt_unit_cost(move)

        # (100 purchase price + 5 non-recoverable duty) / 10 * 2.
        self.assertEqual(result, D("21"))

    def test_missing_or_invalid_exchange_rate_raises(self):
        move = make_receipt(FakePurchaseLine(1, "1", currency=USD))
        for bad_rate in (None, 0, D("-1")):
            with self.subTest(rate=bad_rate):
                with patch.object(svc, "_get_rate", return_value=bad_rate):
                    with self.assertRaises(Exception):
                        svc.get_receipt_unit_cost(move)

    def test_no_cost_returns_none(self):
        move = make_receipt(None, product=make_product(None))
        self.assertIsNone(svc.get_receipt_unit_cost(move))


# --------------------------------------------------------------------------- #
# Explicit product-cost estimate
# --------------------------------------------------------------------------- #
class TestEstimatedUnitCost(unittest.TestCase):

    def test_returns_product_cost(self):
        product = make_product("33")
        self.assertEqual(svc.get_estimated_unit_cost(product), D("33"))

    def test_missing_product_cost_raises(self):
        product = make_product(None)
        with self.assertRaises(Exception):
            svc.get_estimated_unit_cost(product)


# --------------------------------------------------------------------------- #
# Public get_cost() dispatch contract
# --------------------------------------------------------------------------- #
class TestGetCostAPI(unittest.TestCase):

    def test_incoming_direction_dispatches_to_move_cost(self):
        move = object()
        expected = object()

        with patch.object(svc, "get_move_cost", return_value=expected) as cost:
            result = svc.get_cost(svc.Direction.INCOMING, move=move)

        self.assertIs(result, expected)
        cost.assert_called_once_with(move, svc.Direction.INCOMING)

    def test_outgoing_direction_dispatches_to_move_cost(self):
        move = object()
        expected = object()

        with patch.object(svc, "get_move_cost", return_value=expected) as cost:
            result = svc.get_cost(svc.Direction.OUTGOING, move=move)

        self.assertIs(result, expected)
        cost.assert_called_once_with(move, svc.Direction.OUTGOING)

    def test_sales_direction_dispatches_to_sale_line_cost(self):
        line = object()
        expected = object()

        with patch.object(svc, "get_sale_line_cost", return_value=expected) as cost:
            result = svc.get_cost(
                svc.Direction.SALES,
                line=line,
                quantity=D("5"),
                allow_estimate=True,
            )

        self.assertIs(result, expected)
        cost.assert_called_once_with(
            line,
            D("5"),
            allow_estimate=True,
        )

    def test_purchase_direction_dispatches_to_purchase_line_cost(self):
        line = object()
        expected = object()
        bill_date = datetime(2026, 1, 1)

        with patch.object(svc, "get_purchase_line_cost", return_value=expected) as cost:
            result = svc.get_cost(
                svc.Direction.PURCHASE,
                line=line,
                quantity=D("5"),
                allow_estimate=True,
                date=bill_date,
            )

        self.assertIs(result, expected)
        cost.assert_called_once_with(
            line,
            D("5"),
            allow_estimate=True,
            date=bill_date,
        )

    def test_incoming_requires_move(self):
        with self.assertRaises(TypeError):
            svc.get_cost(svc.Direction.INCOMING)

    def test_outgoing_requires_move(self):
        with self.assertRaises(TypeError):
            svc.get_cost(svc.Direction.OUTGOING)

    def test_sales_requires_line(self):
        with self.assertRaises(TypeError):
            svc.get_cost(svc.Direction.SALES)

    def test_purchase_requires_line(self):
        with self.assertRaises(TypeError):
            svc.get_cost(svc.Direction.PURCHASE)

    def test_unknown_direction_raises(self):
        with self.assertRaises(ValueError):
            svc.get_cost("unknown")


if __name__ == "__main__":
    unittest.main()
