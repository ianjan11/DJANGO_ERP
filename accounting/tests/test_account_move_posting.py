"""
Posting, credit notes and reversals with the GRNI / GDNI clearing accounts.

  customer invoice  : Cr Revenue, Dr AR; for SO-backed storable lines also Dr COGS and
                      Cr GDNI (delivered) or Cr Inventory (not yet delivered, estimated cost)
  vendor bill       : Dr GRNI (tagged if a received PO line is open, else untagged), Cr AP
  credit notes      : mirror the above; reason "return" also clears the open GDNI / GRNI that
                      the return picking booked
  reversal          : reverse_move swaps every non-product line

The invariant behind most tests: stock is valued by the PICKING only (Dr/Cr Inventory), and the
invoice/bill only moves cost between COGS/GDNI/GRNI, so Inventory is never booked twice.
"""
from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError

from accounting.models import AccountMove, AccountMoveLine
from accounting.services.account_move_services.reverse_service import (
    create_payload, reverse_move, reverse_qty_invoiced)
from accounting.services.account_move_services.shared.reversal_guard import (
    _assert_prior_lines_reversed)
from accounting.services.account_resolver import Role, resolve_account
from tests.base.accounting_test_case import PRODUCT, ZERO, AccountingTestCase
from tests.factories.account_move_factory import AccountMoveFactory
from tests.factories.product_factory import ProductFactory

State = AccountMove.State

# role -> (internal_group, must allow reconciliation, internal_type or None)
# Edit this table if your chart of accounts is intentionally different.
EXPECTED_ACCOUNTS = {
    Role.INVENTORY: ("ASSET", False, None),
    Role.STOCK_INPUT: ("LIABILITY", True, None),    # GRNI
    Role.STOCK_OUTPUT: ("ASSET", True, None),       # GDNI
    Role.RECEIVABLE: ("ASSET", True, "receivable"),
    Role.PAYABLE: ("LIABILITY", True, "payable"),
    Role.REVENUE: ("INCOME", False, None),
    Role.COGS: ("EXPENSE", False, None),
    Role.EXPENSE: ("EXPENSE", False, None),
    Role.ADJUSTMENT_GAIN: ("INCOME", False, None),
    Role.ADJUSTMENT_EXPENSE: ("EXPENSE", False, None),
}


# --------------------------------------------------------------------------- #
class AccountTypeTests(AccountingTestCase):

    def test_each_role_resolves_to_the_right_group_and_flags(self):
        for role, (group, reconcile, internal_type) in EXPECTED_ACCOUNTS.items():
            with self.subTest(role=role.name):
                account = resolve_account(
                    role, company=self.company, product=self.product, required=False)
                if account is None:
                    self.skipTest(f"{role.name} is not configured (set it on the product/company)")
                self.assertEqual(account.company_id, self.company.pk)
                self.assertTrue(account.is_active)
                self.assertEqual(account.account_type.internal_group, group,
                                 f"{account} should be {group}")
                if reconcile:
                    self.assertTrue(account.allow_reconciliation, f"{account} must allow reconciliation")
                if internal_type:
                    self.assertEqual(account.internal_type, internal_type)

    def test_price_difference_account_is_an_expense_when_configured(self):
        account = resolve_account(Role.PRICE_DIFFERENCE, company=self.company,
                                  product=self.product, required=False)
        if account is None:
            self.skipTest("no price difference account configured")
        self.assertEqual(account.account_type.internal_group, "EXPENSE")

    def test_stock_accounts_are_distinct(self):
        accounts = {self.inventory.pk, self.grni.pk, self.gdni.pk, self.cogs.pk, self.revenue.pk}
        self.assertEqual(len(accounts), 5)


# --------------------------------------------------------------------------- #
class CustomerInvoicePostingTests(AccountingTestCase):

    def test_direct_invoice_posts_revenue_and_receivable_only(self):
        inv = self.customer_invoice(qty=5)                        # no sales order behind it
        self.assert_posted(inv)
        self.assertEqual(self.gl(inv, self.ar(inv.partner)).get().debit, Decimal("500.00"))
        self.assertEqual(self.gl(inv, self.revenue).get().credit, Decimal("500.00"))
        self.assertEqual(inv.lines.exclude(line_type=PRODUCT).count(), 2)
        self.assertFalse(inv.lines.filter(
            account__in=[self.inventory, self.gdni, self.cogs]).exclude(line_type=PRODUCT).exists())

    def test_header_matches_ledger(self):
        inv = self.customer_invoice(qty=5)
        self.assertEqual(inv.amount_untaxed, Decimal("500.00"))
        self.assertEqual(inv.amount_tax, Decimal("0.00"))
        self.assertEqual(inv.amount_total, Decimal("500.00"))
        self.assertEqual(inv.amount_residual, Decimal("500.00"))
        self.assertEqual(inv.payment_state, AccountMove.PaymentState.NOT_PAID)
        self.assertIsNotNone(inv.due_date)
        self.assertTrue(inv.name)

    def test_service_invoice_posts_no_stock_legs(self):
        service = ProductFactory.create(company=self.company, product_type="service")
        inv = self.customer_invoice(qty=1, product=service, price=Decimal("80.00"))
        self.assert_posted(inv)
        self.assertEqual(inv.lines.exclude(line_type=PRODUCT).count(), 2)

    def test_invoice_after_delivery_clears_gdni_into_cogs(self):
        self.stock_up()
        order, line = self.sale(5)
        delivery = self.deliver(order, line, 5)
        inv = self.customer_invoice(5, line=line, order=order)

        self.assert_posted(inv)
        self.assertEqual(self.gl(inv, self.revenue).get().credit, Decimal("500.00"))
        self.assertMoney(self.gl(inv, self.cogs).get().debit, self.value(5))
        self.assertMoney(self.gl(inv, self.gdni).get().credit, self.value(5))
        self.assertFalse(self.gl(inv, self.inventory).exists())        # the delivery already did
        self.assertMoney(self.net(self.gdni), 0)
        self.assertTrue(AccountMoveLine.objects.get(
            move=delivery.account_move, account=self.gdni).reconciled)

    def test_invoice_before_delivery_books_cogs_against_inventory(self):
        self.stock_up()
        order, line = self.sale(5)
        inv = self.customer_invoice(5, line=line, order=order)

        self.assert_posted(inv)
        self.assertMoney(self.gl(inv, self.cogs).get().debit, self.value(5))
        self.assertMoney(self.gl(inv, self.inventory).get().credit, self.value(5))
        self.assertFalse(self.gl(inv, self.gdni).exists())

    def test_invoice_before_delivery_is_refused_when_invoicing_on_delivery(self):
        self.invoice_on_delivered_quantities()
        self.stock_up()
        order, line = self.sale(5)
        with self.assertRaises(ValidationError):
            self.customer_invoice(5, line=line, order=order)
        self.deliver(order, line, 5)
        self.assert_posted(self.customer_invoice(5, line=line, order=order))

    def test_delivery_after_invoice_posts_nothing_more(self):
        self.stock_up()
        order, line = self.sale(5)
        self.customer_invoice(5, line=line, order=order)
        delivery = self.deliver(order, line, 5)

        delivery.refresh_from_db()
        self.assertIsNone(delivery.account_move)                  # already costed by the invoice
        self.assertMoney(self.net(self.inventory), -self.value(5))
        self.assertMoney(self.net(self.gdni), 0)

    def test_partial_invoices_clear_gdni_exactly(self):
        self.stock_up()
        order, line = self.sale(5)
        self.deliver(order, line, 5)
        first = self.customer_invoice(2, line=line, order=order)
        self.assertMoney(self.gl(first, self.cogs).get().debit, self.value(2))
        second = self.customer_invoice(3, line=line, order=order)
        self.assertMoney(self.gl(second, self.cogs).get().debit, self.value(3))

        self.assertMoney(self.net(self.cogs), self.value(5))
        self.assertMoney(self.net(self.gdni), 0)
        self.assertMoney(self.net(self.inventory), -self.value(5))


# --------------------------------------------------------------------------- #
class VendorBillPostingTests(AccountingTestCase):

    def test_bill_for_received_po_clears_the_receipt_grni(self):
        order, line = self.purchase(10)
        receipt = self.receive(order, line, 10)
        bill = self.vendor_bill(10, line=line, order=order)

        self.assert_posted(bill)
        self.assertMoney(self.gl(bill, self.grni).get().debit, self.value(10))
        self.assertMoney(self.gl(bill, self.ap(order.partner)).get().credit, self.value(10))
        self.assertFalse(self.gl(bill, self.inventory).exists())       # receipt capitalised it
        self.assertTrue(AccountMoveLine.objects.get(
            move=receipt.account_move, account=self.grni).reconciled)

    def test_bill_before_receipt_is_refused_when_billing_on_received_quantities(self):
        order, line = self.purchase(10)                       # default policy: 'receive'
        with self.assertRaises(ValidationError):
            self.vendor_bill(10, line=line, order=order)
        self.assertEqual(AccountMove.objects.filter(
            company=self.company, move_type="in_invoice", state=State.POSTED).count(), 0)

    def test_bill_cannot_exceed_the_received_quantity(self):
        order, line = self.purchase(10)
        self.receive(order, line, 6)
        with self.assertRaises(ValidationError):
            self.vendor_bill(10, line=line, order=order)
        bill = self.vendor_bill(6, line=line, order=order)    # what was received is billable
        self.assert_posted(bill)
        self.assertMoney(self.gl(bill, self.grni).get().debit, self.value(6))

    def test_bill_before_receipt_debits_open_grni(self):
        self.bill_on_ordered_quantities()
        order, line = self.purchase(10)
        bill = self.vendor_bill(10, line=line, order=order)

        self.assert_posted(bill)
        self.assertMoney(self.gl(bill, self.grni).get().debit, self.value(10))
        self.assertFalse(self.gl(bill, self.inventory).exists())

    def test_partly_received_po_splits_cleared_and_open_grni(self):
        self.bill_on_ordered_quantities()
        order, line = self.purchase(10)
        self.receive(order, line, 6)
        bill = self.vendor_bill(10, line=line, order=order)

        grni_lines = self.gl(bill, self.grni)
        self.assertEqual(grni_lines.count(), 2)                         # cleared 6 + open 4
        self.assertMoney(sum(l.debit for l in grni_lines), self.value(10))
        self.assertMoney(self.net(self.grni), self.value(4))            # 4 billed, not yet received

    def test_direct_bill_for_storable_debits_untagged_grni(self):
        bill = self.vendor_bill(10)                                     # no purchase order
        self.assert_posted(bill)
        self.assertMoney(self.gl(bill, self.grni).get().debit, self.value(10))
        self.assertFalse(self.gl(bill, self.inventory).exists())

    def test_service_bill_debits_expense(self):
        service = ProductFactory.create(company=self.company, product_type="service")
        bill = self.vendor_bill(1, product=service, price=Decimal("60.00"))
        self.assert_posted(bill)
        debit_lines = bill.lines.exclude(line_type=PRODUCT).filter(debit__gt=0)
        self.assertEqual(debit_lines.get().debit, Decimal("60.00"))
        self.assertEqual(debit_lines.get().account.account_type.internal_group, "EXPENSE")
        self.assertFalse(self.gl(bill, self.grni).exists())

    def test_manual_valuation_product_is_capitalised_by_the_bill(self):
        manual = ProductFactory.create(company=self.company)
        manual.inventory_valuation = "manual"
        manual.save(update_fields=["inventory_valuation"])
        inventory = resolve_account(Role.INVENTORY, company=self.company, product=manual)
        bill = self.vendor_bill(5, product=manual, price=Decimal("10.00"), account=inventory)
        self.assertEqual(self.gl(bill, inventory).get().debit, Decimal("50.00"))
        self.assertFalse(self.gl(bill, self.grni).exists())


# --------------------------------------------------------------------------- #
class CreditNoteTests(AccountingTestCase):

    def test_direct_customer_credit_note_reverses_revenue_and_reduces_receivable(self):
        note = self.customer_invoice(2, move_type="out_refund")
        self.assert_posted(note)
        control = note.lines.get(line_type=AccountMoveLine.LineType.RECEIVABLE)
        self.assertEqual(control.credit, Decimal("200.00"))
        debit = note.lines.exclude(line_type=PRODUCT).filter(debit__gt=0).get()
        self.assertEqual(debit.debit, Decimal("200.00"))
        self.assertEqual(debit.account.account_type.internal_group, "INCOME")
        self.assertEqual(note.amount_total, Decimal("200.00"))
        self.assertEqual(note.amount_residual, Decimal("200.00"))
        self.assertFalse(note.lines.filter(
            account__in=[self.inventory, self.gdni, self.cogs]).exclude(line_type=PRODUCT).exists())

    def test_direct_vendor_credit_note_reduces_payable(self):
        service = ProductFactory.create(company=self.company, product_type="service")
        note = self.vendor_bill(1, product=service, price=Decimal("60.00"), move_type="in_refund")
        self.assert_posted(note)
        self.assertEqual(self.gl(note, self.ap(note.partner)).get().debit, Decimal("60.00"))
        credit = note.lines.exclude(line_type=PRODUCT).filter(credit__gt=0).get()
        self.assertEqual(credit.credit, Decimal("60.00"))
        self.assertEqual(credit.account.account_type.internal_group, "EXPENSE")

    def test_customer_return_credit_note_clears_gdni_into_cogs(self):
        self.stock_up()
        order, line = self.sale(5)
        delivery = self.deliver(order, line, 5)
        self.customer_invoice(5, line=line, order=order)
        self.sales_return(order, line, 2, delivery.moves.get())      # after invoicing: open GDNI

        note = self.customer_invoice(2, line=line, order=order, move_type="out_refund",
                                     reversal_reason="return")
        self.assert_posted(note)
        self.assertMoney(self.gl(note, self.gdni).get().debit, self.value(2))
        self.assertMoney(self.gl(note, self.cogs).get().credit, self.value(2))
        self.assertMoney(self.net(self.gdni), 0)                     # nothing left open
        self.assertMoney(self.net(self.cogs), self.value(3))         # 5 sold - 2 returned
        self.assertMoney(self.net(self.inventory), -self.value(3))   # 5 out - 2 back

    def test_vendor_return_credit_note_clears_grni(self):
        order, line = self.purchase(10)
        received = self.receive(order, line, 10)
        self.vendor_bill(10, line=line, order=order)
        self.purchase_return(order, line, 4, received.moves.get())   # after billing: open GRNI

        note = self.vendor_bill(4, line=line, order=order, move_type="in_refund",
                                reversal_reason="return")
        self.assert_posted(note)
        self.assertMoney(self.gl(note, self.grni).get().credit, self.value(4))
        self.assertMoney(self.net(self.grni), 0)
        self.assertMoney(self.net(self.inventory), self.value(6))    # 10 in - 4 sent back

    def test_credit_note_cannot_be_built_twice(self):
        from accounting.services.account_move_services.credit_note_account_move import (
            build_account_move_credit_notes)
        note = self.customer_invoice(2, move_type="out_refund")
        with self.assertRaises(ValidationError):
            build_account_move_credit_notes(note, self.user)

    def test_refund_cannot_go_through_the_invoice_builder(self):
        from accounting.services.account_move_services.invoice_account_move_services import (
            build_invoice_account_move)
        note = self.customer_invoice(2, move_type="out_refund", state="draft")
        with self.assertRaises(ValidationError):
            build_invoice_account_move(note, self.user)

    def test_posted_invoice_cannot_be_rebuilt_without_a_reversal(self):
        from accounting.services.account_move_services.invoice_account_move_services import (
            build_invoice_account_move)
        inv = self.customer_invoice(2)
        with self.assertRaises(ValidationError):
            build_invoice_account_move(inv, self.user)

    def test_invoice_without_lines_cannot_be_posted(self):
        with self.assertRaises(ValidationError):
            AccountMoveFactory.create(
                self.company, move_type="out_invoice", lines=[], user=self.user, state="posted")


# --------------------------------------------------------------------------- #
class ReversalTests(AccountingTestCase):

    def reverse(self, move, reason="cancelled"):
        return reverse_move(create_payload(
            ref=move.name, reason=reason, amount=str(move.amount_total),
            source="move", origin_id=move.pk, origin_type="invoice"), self.user)

    def assert_fully_reversed(self, original, reversal):
        net = defaultdict(Decimal)
        for l in original.lines.exclude(line_type=PRODUCT):
            net[(l.account_id, l.partner_id)] += l.debit - l.credit
        for l in reversal.lines.all():
            net[(l.account_id, l.partner_id)] += l.debit - l.credit
        self.assertTrue(all(v == 0 for v in net.values()), dict(net))

    def test_reversing_a_direct_invoice(self):
        inv = self.customer_invoice(5)
        rev = self.reverse(inv)

        self.assert_posted(rev)
        self.assertEqual(rev.move_type, AccountMove.MoveType.OUT_REFUND)
        self.assertEqual(rev.reversal_of, inv)
        self.assertEqual(rev.reversal_reason, "cancelled")
        self.assertTrue(rev.name.startswith("REV: "))
        self.assertEqual(rev.journal, inv.journal)
        self.assertEqual(rev.origin_type, "account_move")
        self.assertEqual(str(rev.origin_id), str(inv.pk))
        self.assertTrue(rev.is_reversal)
        self.assert_fully_reversed(inv, rev)
        inv.refresh_from_db()
        self.assertEqual(inv.amount_residual, ZERO)
        self.assertMoney(self.net(self.ar(inv.partner)), 0)
        self.assertMoney(self.net(self.revenue), 0)

    def test_reversal_swaps_every_line_side(self):
        inv = self.customer_invoice(5)
        rev = self.reverse(inv)
        originals = inv.lines.exclude(line_type=PRODUCT)
        self.assertEqual(rev.lines.count(), originals.count())
        for line in originals:
            mirror = rev.lines.get(account=line.account)
            self.assertEqual((mirror.debit, mirror.credit), (line.credit, line.debit))
            self.assertEqual(mirror.line_type, line.line_type)

    def test_reversing_a_vendor_bill(self):
        bill = self.vendor_bill(10)
        rev = self.reverse(bill)
        self.assertEqual(rev.move_type, AccountMove.MoveType.IN_REFUND)
        self.assert_fully_reversed(bill, rev)
        self.assertMoney(self.net(self.grni), 0)
        self.assertMoney(self.net(self.ap(bill.partner)), 0)

    def test_reversing_an_so_invoice_returns_cost_to_gdni_not_inventory(self):
        self.stock_up()
        order, line = self.sale(5)
        self.deliver(order, line, 5)
        inv = self.customer_invoice(5, line=line, order=order)
        rev = self.reverse(inv)

        self.assert_fully_reversed(inv, rev)
        self.assertMoney(self.net(self.cogs), 0)
        self.assertMoney(self.net(self.revenue), 0)
        self.assertMoney(self.net(self.ar(inv.partner)), 0)
        self.assertMoney(self.net(self.gdni), self.value(5))        # delivered, no longer invoiced
        self.assertMoney(self.net(self.inventory), -self.value(5))  # stock value untouched

    def test_reverse_qty_invoiced_restores_the_order_line(self):
        order, line = self.sale(5)
        inv = self.customer_invoice(5, line=line, order=order)
        line.refresh_from_db()
        self.assertEqual(line.qty_invoiced, Decimal("5"))
        reverse_qty_invoiced(inv)
        line.refresh_from_db()
        self.assertEqual(line.qty_invoiced, Decimal("0"))

    def test_cannot_reverse_more_than_invoiced(self):
        order, line = self.sale(5)
        inv = self.customer_invoice(5, line=line, order=order)
        reverse_qty_invoiced(inv)
        with self.assertRaises(ValidationError):
            reverse_qty_invoiced(inv)

    def test_reversal_guard_allows_reposting_only_after_a_full_reversal(self):
        inv = self.customer_invoice(5)
        with self.assertRaises(ValidationError):
            _assert_prior_lines_reversed(inv)
        self.reverse(inv)
        _assert_prior_lines_reversed(inv)                           # no longer raises

    def test_journal_entries_cannot_be_reversed(self):
        entry = AccountMoveFactory.create(self.company, user=self.user, state="posted")
        with self.assertRaises(ValidationError):
            self.reverse(entry)

    def test_unknown_source_is_refused(self):
        with self.assertRaises(ValidationError):
            reverse_move(create_payload(ref="x", reason="r", amount="1", source="bogus",
                                        origin_id=1, origin_type="x"), self.user)


# --------------------------------------------------------------------------- #
class InventoryIsNeverOvervaluedTests(AccountingTestCase):
    """Picking + counterpart invoice/bill, in either order: Inventory carries the stock value once."""

    def test_receipt_then_bill(self):
        order, line = self.purchase(10)
        self.receive(order, line, 10)
        self.vendor_bill(10, line=line, order=order)
        self.assertMoney(self.net(self.inventory), self.value(10))
        self.assertMoney(self.net(self.grni), 0)
        self.assertMoney(self.net(self.ap(order.partner)), -self.value(10))
        self.assert_ledger_sane()

    def test_bill_then_receipt(self):
        self.bill_on_ordered_quantities()
        order, line = self.purchase(10)
        self.vendor_bill(10, line=line, order=order)
        self.receive(order, line, 10)
        self.assertMoney(self.net(self.inventory), self.value(10))
        self.assertMoney(self.net(self.grni), 0)
        self.assertMoney(self.net(self.ap(order.partner)), -self.value(10))
        self.assert_ledger_sane()

    def test_delivery_then_invoice(self):
        self.stock_up()
        order, line = self.sale(5)
        self.deliver(order, line, 5)
        self.customer_invoice(5, line=line, order=order)
        self.assertMoney(self.net(self.inventory), -self.value(5))
        self.assertMoney(self.net(self.gdni), 0)
        self.assertMoney(self.net(self.cogs), self.value(5))
        self.assertMoney(self.net(self.ar(order.partner)), 500)
        self.assert_ledger_sane()

    def test_invoice_then_delivery(self):
        self.stock_up()
        order, line = self.sale(5)
        self.customer_invoice(5, line=line, order=order)
        self.deliver(order, line, 5)
        self.assertMoney(self.net(self.inventory), -self.value(5))
        self.assertMoney(self.net(self.gdni), 0)
        self.assertMoney(self.net(self.cogs), self.value(5))
        self.assert_ledger_sane()

    def test_return_before_invoicing_then_invoice_the_rest(self):
        self.stock_up()
        order, line = self.sale(5)
        delivery = self.deliver(order, line, 5)
        self.sales_return(order, line, 2, delivery.moves.get())      # netted against open GDNI
        self.customer_invoice(3, line=line, order=order)
        self.assertMoney(self.net(self.inventory), -self.value(3))
        self.assertMoney(self.net(self.gdni), 0)
        self.assertMoney(self.net(self.cogs), self.value(3))
        self.assertMoney(self.net(self.ar(order.partner)), 300)
        self.assert_ledger_sane()

    def test_return_after_invoicing_and_credit_note(self):
        self.stock_up()
        order, line = self.sale(5)
        delivery = self.deliver(order, line, 5)
        self.customer_invoice(5, line=line, order=order)
        self.sales_return(order, line, 2, delivery.moves.get())
        self.customer_invoice(2, line=line, order=order, move_type="out_refund",
                              reversal_reason="return")
        self.assertMoney(self.net(self.inventory), -self.value(3))
        self.assertMoney(self.net(self.gdni), 0)
        self.assertMoney(self.net(self.cogs), self.value(3))
        self.assertMoney(self.net(self.ar(order.partner)), 300)      # 500 invoiced - 200 credited
        self.assert_ledger_sane()

    def test_purchase_return_after_billing_and_vendor_credit_note(self):
        order, line = self.purchase(10)
        received = self.receive(order, line, 10)
        self.vendor_bill(10, line=line, order=order)
        self.purchase_return(order, line, 4, received.moves.get())
        self.vendor_bill(4, line=line, order=order, move_type="in_refund", reversal_reason="return")
        self.assertMoney(self.net(self.inventory), self.value(6))
        self.assertMoney(self.net(self.grni), 0)
        self.assertMoney(self.net(self.ap(order.partner)), -self.value(6))
        self.assert_ledger_sane()

    def test_reversed_invoice_leaves_inventory_unchanged(self):
        self.stock_up()
        order, line = self.sale(5)
        self.deliver(order, line, 5)
        inv = self.customer_invoice(5, line=line, order=order)
        before = self.net(self.inventory)
        reverse_move(create_payload(ref=inv.name, reason="cancelled", amount=str(inv.amount_total),
                                    source="move", origin_id=inv.pk, origin_type="invoice"), self.user)
        self.assertEqual(self.net(self.inventory), before)
        self.assert_ledger_sane()