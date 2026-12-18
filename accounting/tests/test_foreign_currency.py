"""
Foreign-currency documents. Company currency is TZS (CompanyFactory); documents are in USD.

Rate convention (from the services): company_amount = document_amount * rate, so
rate = TZS per 1 USD (derived from the product cost, see setUp). Exchange rates are stored in ExchangeRate. Tests update the effective rate between documents
so each document uses the rate available on its transaction date.

Rules these tests pin down (from the services):
  * revenue / AR / AP / tax / GRNI lines carry foreign_currency + original_amount;
  * COGS, GDNI and Inventory legs are company-currency only (cost is never converted again);
  * a bill clears GRNI only up to what it converts to at ITS rate; the difference stays open;
  * a credit note uses its own currency_rate if set, else the original's, else the market rate;
  * a reversal mirrors currency, foreign_currency and original_amount of every line.
"""

from collections import defaultdict
from decimal import Decimal

from django.utils import timezone

from django.core.exceptions import ValidationError

from accounting.models import AccountMove, AccountMoveLine
from core.models import Currency, ExchangeRate
from core.services.currency_exchange_service import CurrencyConversionError
from tests.base.accounting_test_case import PRODUCT, AccountingTestCase
from tests.factories.product_factory import ProductFactory
from tests.factories.purchase_order_factory import PurchaseOrderFactory
from accounting.services.account_move_services.reverse_service import create_payload, reverse_move


class ForeignCurrencyTests(AccountingTestCase):

    def setUp(self):
        super().setUp()
        # Chosen so that a 10 USD unit price converts exactly to the product's cost: receipts then
        # leave the average cost unchanged and these tests stay about FX only. Receipts that DO
        # change the average cost are covered in test_average_cost_receipts.py.
        self.rate = (self.cost / Decimal("10")).quantize(Decimal("0.000001"))
        self.rate_up = (self.rate * Decimal("1.04")).quantize(Decimal("0.000001"))
        self.rate_down = (self.rate * Decimal("0.96")).quantize(Decimal("0.000001"))
        self.usd, _ = Currency.objects.get_or_create(
            code="USD", defaults={"name": "US Dollar", "symbol": "$"})
        self.assertNotEqual(self.usd, self.company.currency)
        self.rate_date = timezone.localdate()
        self.current_rate = self.rate
        self.set_exchange_rate(self.current_rate)

    # -- helpers ------------------------------------------------------------ #
    def set_exchange_rate(self, rate, *, date=None):
        """Create, update, or remove the real company/USD exchange-rate row."""
        date = date or self.rate_date
        lookup = {
            "company": self.company,
            "currency": self.usd,
            "date": date,
        }

        if rate is None:
            ExchangeRate.objects.filter(**lookup).delete()
            return

        ExchangeRate.objects.update_or_create(
            **lookup,
            defaults={"rate": Decimal(str(rate))},
        )

    def tzs(self, usd, rate=None):
        return (Decimal(usd) * (rate or self.rate)).quantize(Decimal("0.01"))

    def usd_invoice(self, qty=5, price="40.00", **kwargs):
        kwargs.setdefault("currency", self.usd)
        return self.customer_invoice(qty, price=Decimal(price), **kwargs)

    def usd_po(self, qty=10, price="10.00"):
        order = PurchaseOrderFactory.create(
            company=self.company, user=self.user, currency=self.usd,
            lines=[(self.product, qty, Decimal(price))])
        return order, order.lines.get()

    def foreign_lines(self, move):
        return move.lines.exclude(line_type=PRODUCT).filter(foreign_currency=self.usd)

    # -- baseline ----------------------------------------------------------- #
    def test_company_currency_invoice_has_no_foreign_legs(self):
        inv = self.customer_invoice(5)
        self.assertEqual(inv.currency, self.company.currency)
        self.assertEqual(inv.currency_rate, Decimal("1"))
        self.assertFalse(inv.lines.filter(foreign_currency__isnull=False).exists())

    # -- customer invoices -------------------------------------------------- #
    def test_foreign_invoice_converts_to_company_currency(self):
        inv = self.usd_invoice(5, "40.00")                       # 200 USD
        self.assert_posted(inv)
        self.assertEqual(inv.currency, self.usd)
        self.assertEqual(inv.currency_rate, self.rate)
        self.assertEqual(inv.amount_untaxed, self.tzs(200))
        self.assertEqual(inv.amount_total, self.tzs(200))
        self.assertEqual(inv.amount_residual, self.tzs(200))      # residual is in company currency
        self.assertEqual(self.gl(inv, self.revenue).get().credit, self.tzs(200))
        self.assertEqual(self.gl(inv, self.ar(inv.partner)).get().debit, self.tzs(200))

    def test_revenue_and_receivable_carry_the_document_amount(self):
        inv = self.usd_invoice(5, "40.00")
        revenue = self.gl(inv, self.revenue).get()
        receivable = self.gl(inv, self.ar(inv.partner)).get()
        self.assertEqual(revenue.foreign_currency, self.usd)
        self.assertEqual(receivable.foreign_currency, self.usd)
        self.assertEqual(revenue.original_amount, Decimal("-200.00"))   # credit -> negative
        self.assertEqual(abs(receivable.original_amount), Decimal("200.00"))

    def test_foreign_amounts_net_to_zero(self):
        inv = self.usd_invoice(5, "40.00")
        total = sum(l.original_amount for l in self.foreign_lines(inv))
        self.assertEqual(total, Decimal("0.00"))

    def test_stock_legs_stay_in_company_currency(self):
        self.stock_up()
        order, line = self.sale(5)
        self.deliver(order, line, 5)
        inv = self.usd_invoice(5, "40.00", line=line, order=order)

        self.assert_posted(inv)
        cogs, gdni = self.gl(inv, self.cogs).get(), self.gl(inv, self.gdni).get()
        self.assertMoney(cogs.debit, self.value(5))               # cost, NOT multiplied by the rate
        self.assertMoney(gdni.credit, self.value(5))
        self.assertIsNone(cogs.foreign_currency)
        self.assertIsNone(gdni.foreign_currency)
        self.assertEqual(self.gl(inv, self.revenue).get().credit, self.tzs(200))
        self.assertMoney(self.net(self.gdni), 0)

    def test_cogs_does_not_depend_on_the_rate(self):
        self.stock_up()
        order, line = self.sale(5)
        self.deliver(order, line, 5)
        self.usd_invoice(2, "40.00", line=line, order=order)
        self.current_rate = self.rate_up
        self.set_exchange_rate(self.current_rate)
        second = self.usd_invoice(3, "40.00", line=line, order=order)

        self.assertEqual(second.currency_rate, self.rate_up)
        self.assertEqual(self.gl(second, self.revenue).get().credit, self.tzs(120, self.rate_up))
        self.assertMoney(self.net(self.cogs), self.value(5))
        self.assertMoney(self.net(self.gdni), 0)
        self.assertMoney(self.net(self.inventory), -self.value(5))
        self.assert_ledger_sane()

    # -- vendor bills ------------------------------------------------------- #
    def test_foreign_receipt_and_bill_at_the_same_rate(self):
        order, line = self.usd_po(10, "10.00")                   # 100 USD
        receipt = self.receive(order, line, 10)

        move = self.assert_posted(receipt.account_move)
        grni = self.gl(move, self.grni).get()
        self.assertMoney(grni.credit, self.tzs(100))
        self.assertEqual(grni.foreign_currency, self.usd)
        self.assertEqual(abs(grni.original_amount), Decimal("100.00"))
        inventory = self.gl(move, self.inventory).get()
        self.assertMoney(inventory.debit, self.tzs(100))
        self.assertIsNone(inventory.foreign_currency)             # stock leg is company currency
        self.assertEqual(move.currency_rate, self.rate)

        bill = self.vendor_bill(10, line=line, order=order, price=Decimal("10.00"), currency=self.usd)
        self.assert_posted(bill)
        self.assertMoney(self.gl(bill, self.ap(order.partner)).get().credit, self.tzs(100))
        self.assertMoney(self.net(self.grni), 0)
        self.assertMoney(self.net(self.inventory), self.tzs(100))

    def test_rate_rise_between_receipt_and_bill_leaves_open_grni(self):
        order, line = self.usd_po(10, "10.00")
        self.receive(order, line, 10)
        self.current_rate = self.rate_up
        self.set_exchange_rate(self.current_rate)
        bill = self.vendor_bill(10, line=line, order=order, price=Decimal("10.00"), currency=self.usd)

        self.assertEqual(self.gl(bill, self.grni).count(), 2)     # cleared (receipt value) + open (rate difference)
        self.assertMoney(self.net(self.grni), self.tzs(100, self.rate_up) - self.tzs(100))
        self.assertMoney(self.net(self.ap(order.partner)), -self.tzs(100, self.rate_up))
        self.assertMoney(self.net(self.inventory), self.tzs(100))  # stock keeps the receipt-date value

    def test_rate_fall_between_receipt_and_bill_leaves_credit_in_grni(self):
        order, line = self.usd_po(10, "10.00")
        self.receive(order, line, 10)
        self.current_rate = self.rate_down
        self.set_exchange_rate(self.current_rate)
        bill = self.vendor_bill(10, line=line, order=order, price=Decimal("10.00"), currency=self.usd)

        self.assertMoney(self.gl(bill, self.grni).get().debit, self.tzs(100, self.rate_down))
        self.assertMoney(self.net(self.grni), self.tzs(100, self.rate_down) - self.tzs(100))
        self.assertMoney(self.net(self.ap(order.partner)), -self.tzs(100, self.rate_down))
        self.assertMoney(self.net(self.inventory), self.tzs(100))

    # -- credit notes ------------------------------------------------------- #
    def test_foreign_customer_credit_note_converts(self):
        note = self.usd_invoice(2, "40.00", move_type="out_refund")   # 80 USD
        self.assert_posted(note)
        self.assertEqual(note.currency_rate, self.rate)
        self.assertEqual(note.amount_total, self.tzs(80))
        control = note.lines.get(line_type=AccountMoveLine.LineType.RECEIVABLE)
        self.assertEqual(control.credit, self.tzs(80))
        self.assertEqual(control.foreign_currency, self.usd)
        debit = note.lines.exclude(line_type=PRODUCT).filter(debit__gt=0).get()
        self.assertEqual(debit.debit, self.tzs(80))
        self.assertEqual(debit.foreign_currency, self.usd)

    def test_credit_note_keeps_its_own_rate_when_set(self):
        note = self.usd_invoice(2, "40.00", move_type="out_refund", currency_rate=self.rate_down)
        self.assertEqual(note.currency_rate, self.rate_down)
        self.assertEqual(note.amount_total, self.tzs(80, self.rate_down))

    def test_credit_note_without_any_rate_is_refused(self):
        self.current_rate = None
        self.set_exchange_rate(None)
        with self.assertRaises((ValidationError, CurrencyConversionError)):
            self.usd_invoice(2, "40.00", move_type="out_refund")

    def test_foreign_vendor_credit_note_reduces_payable(self):
        service = ProductFactory.create(company=self.company, product_type="service")
        note = self.vendor_bill(1, product=service, price=Decimal("60.00"),
                                move_type="in_refund", currency=self.usd)
        self.assert_posted(note)
        self.assertEqual(self.gl(note, self.ap(note.partner)).get().debit, self.tzs(60))
        self.assertEqual(self.gl(note, self.ap(note.partner)).get().foreign_currency, self.usd)

    # -- reversal ----------------------------------------------------------- #
    def test_reversal_mirrors_currency_and_foreign_amounts(self):
        inv = self.usd_invoice(5, "40.00")
        rev = reverse_move(create_payload(
            ref=inv.name, reason="cancelled", amount=str(inv.amount_total),
            source="move", origin_id=inv.pk, origin_type="invoice"), self.user)

        self.assert_posted(rev)
        self.assertEqual(rev.currency, self.usd)
        company_net, foreign_net = defaultdict(Decimal), defaultdict(Decimal)
        for l in inv.lines.exclude(line_type=PRODUCT):
            company_net[l.account_id] += l.debit - l.credit
            foreign_net[l.account_id] += l.original_amount
        for l in rev.lines.all():
            self.assertEqual(l.foreign_currency_id, inv.lines.get(
                account=l.account, line_type=l.line_type).foreign_currency_id)
            company_net[l.account_id] += l.debit - l.credit
            foreign_net[l.account_id] += l.original_amount
        self.assertTrue(all(v == 0 for v in company_net.values()), dict(company_net))
        self.assertTrue(all(v == 0 for v in foreign_net.values()), dict(foreign_net))
        self.assertMoney(self.net(self.ar(inv.partner)), 0)
        self.assert_ledger_sane()
