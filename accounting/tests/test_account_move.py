from decimal import Decimal

from django.core.exceptions import ValidationError

from accounting.models import AccountMove, AccountMoveLine
from accounting.services.account_resolver import Role, resolve_account
from tests.base.stock_test_case import StockTestCase
from tests.factories.account_move_factory import AccountMoveFactory
from tests.factories.accounting_helpers import get_journal, get_payment_term

State = AccountMove.State


class JournalEntryTests(StockTestCase):

    def setUp(self):
        super().setUp()
        self.expense = resolve_account(Role.ADJUSTMENT_EXPENSE, company=self.company)
        self.gain = resolve_account(Role.ADJUSTMENT_GAIN, company=self.company)

    def entry(self, **kwargs):
        return AccountMoveFactory.create(self.company, user=self.user, **kwargs)

    def test_default_entry_is_balanced_draft(self):
        move = self.entry()
        self.assertEqual(move.move_type, AccountMove.MoveType.ENTRY)
        self.assertEqual(move.state, State.DRAFT)
        self.assertEqual(move.lines.count(), 2)
        self.assertTrue(move.is_balanced())
        self.assertEqual(move.total_debit, Decimal("100"))
        self.assertEqual(move.total_credit, Decimal("100"))
        self.assertEqual(move.currency, self.company.currency)

    def test_post_sets_state_name_and_audit_fields(self):
        move = self.entry(state="posted")
        self.assertEqual(move.state, State.POSTED)
        self.assertTrue(move.name)
        self.assertEqual(move.posted_by, self.user)
        self.assertIsNotNone(move.posted_at)

    def test_post_defaults_line_dates_to_issue_date(self):
        move = self.entry(state="posted")
        self.assertTrue(all(l.date == move.issue_date for l in move.lines.all()))

    def test_posted_entries_get_distinct_names(self):
        self.assertNotEqual(self.entry(state="posted").name, self.entry(state="posted").name)

    def test_unbalanced_entry_cannot_be_posted(self):
        move = self.entry(lines=[(self.expense, 100, 0)])
        self.assertFalse(move.is_balanced())
        with self.assertRaises(ValidationError):
            move.post(self.user)
        move.refresh_from_db()
        self.assertEqual(move.state, State.DRAFT)

    def test_custom_lines_and_partner_on_lines(self):
        move = self.entry(lines=[(self.expense, "25.50", 0), (self.gain, 0, "25.50")])
        self.assertEqual(move.total_debit, Decimal("25.50"))
        self.assertTrue(move.is_balanced())

class AccountMoveRulesTests(StockTestCase):

    def test_invoice_type_flags_and_payment_direction(self):
        cases = {
            "out_invoice": (True, "INCOMING"),
            "in_refund": (True, "INCOMING"),
            "in_invoice": (True, "OUTGOING"),
            "out_refund": (True, "OUTGOING"),
            "entry": (False, ""),
        }
        for move_type, (is_invoice, direction) in cases.items():
            with self.subTest(move_type=move_type):
                move = AccountMove(move_type=move_type)
                self.assertEqual(move.is_invoice, is_invoice)
                self.assertEqual(move.payment_direction, direction)

    def test_is_reversal_follows_reversal_of(self):
        original = AccountMoveFactory.create(self.company, user=self.user, state="posted")
        reversal = AccountMove(move_type="entry", reversal_of=original)
        self.assertTrue(reversal.is_reversal)
        self.assertFalse(original.is_reversal)

    def test_invoice_needs_payment_term_or_due_date(self):
        move = AccountMove(move_type="out_invoice", company=self.company,
                           currency=self.company.currency,
                           journal=get_journal(self.company, "out_invoice"))
        with self.assertRaises(ValidationError):
            move.clean()
        move.payment_term = get_payment_term(self.company)
        move.clean()

    def test_entry_cannot_carry_invoice_fields(self):
        move = AccountMove(move_type="entry", fulfillment_location=self.warehouse)
        with self.assertRaises(ValidationError):
            move.clean()

class InvoiceTests(StockTestCase):

    def invoice(self, move_type="out_invoice", **kwargs):
        kwargs.setdefault("lines", [(self.product, 5, Decimal("100.00"))])
        return AccountMoveFactory.create(self.company, move_type=move_type, user=self.user, **kwargs)

    def test_draft_invoice_has_product_lines_and_totals(self):
        move = self.invoice()
        self.assertEqual(move.state, State.DRAFT)
        self.assertIsNotNone(move.partner)
        self.assertEqual(move.payment_term, get_payment_term(self.company))
        line = move.lines.get()
        self.assertEqual(line.line_type, AccountMoveLine.LineType.PRODUCT)
        self.assertEqual(line.product, self.product)
        self.assertEqual(move.untaxed_amount, Decimal("500.00"))
        self.assertEqual(move.total_amount, Decimal("500.00"))

    def test_line_defaults_uom_and_date(self):
        line = self.invoice().lines.get()
        self.assertEqual(line.product_uom, self.product.uom)
        self.assertEqual(line.date, line.move.issue_date)
        self.assertEqual(line.quantity_in_storage_uom, Decimal("5"))

    def test_posting_a_customer_invoice_gives_a_balanced_posted_move(self):
        move = self.invoice(state="posted")
        self.assertEqual(move.state, State.POSTED)
        self.assertTrue(move.name)
        self.assertTrue(move.is_balanced())

    def test_posting_a_vendor_bill(self):
        move = self.invoice("in_invoice", state="posted")
        self.assertEqual(move.state, State.POSTED)
        self.assertTrue(move.is_balanced())

class AccountMoveLineValidationTests(StockTestCase):

    def setUp(self):
        super().setUp()
        self.move = AccountMoveFactory.create(self.company, user=self.user)
        self.account = resolve_account(Role.ADJUSTMENT_GAIN, company=self.company)

    def test_product_line_requires_product_quantity_and_price(self):
        line = AccountMoveLine(move=self.move, account=self.account,
                               line_type=AccountMoveLine.LineType.PRODUCT, price_unit=1)
        with self.assertRaises(ValidationError):
            line.clean()

    def test_plain_line_cannot_carry_a_product(self):
        line = AccountMoveLine(move=self.move, account=self.account,
                               line_type=AccountMoveLine.LineType.PLAIN, product=self.product)
        with self.assertRaises(ValidationError):
            line.clean()