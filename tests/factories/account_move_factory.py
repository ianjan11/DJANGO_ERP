from decimal import Decimal

from accounting.models import AccountMove, AccountMoveLine
from accounting.services.account_resolver import Role, resolve_account
from tests.factories.accounting_helpers import get_journal, get_payment_term
from tests.factories.factory_utils import to_decimal
from tests.factories.partner_factory import PartnerFactory
from tests.factories.stock_helpers import get_warehouse

OUT = ("out_invoice", "out_refund")


class AccountMoveFactory:
    """
    Journal entry:
        AccountMoveFactory.create(company, lines=[(acc_a, 100, 0), (acc_b, 0, 100)], state="posted", user=user)
      with no `lines` it books Dr Inventory Adjustment Expense / Cr Inventory Adjustment Gain 100.00.

    Invoice / credit note (move_type out_invoice | out_refund | in_invoice | in_refund):
        AccountMoveFactory.create(company, move_type="out_invoice", lines=[(product, 5, Decimal("100"))])
      Product lines only. state="posted" runs post_invoice / post_refund_invoices, which build
      the receivable/payable and tax lines.
    """

    @classmethod
    def create(cls, company, move_type="entry", lines=None, partner=None, journal=None,
               user=None, state="draft", warehouse=None, **overrides):
        is_invoice = move_type in AccountMove.INVOICE_TYPES
        data = {
            "move_type": move_type,
            "company": company,
            "currency": company.currency,
            "journal": journal or get_journal(company, move_type),
            "partner": partner,
            "created_by": user,
        }
        if is_invoice:
            data["partner"] = partner or PartnerFactory.create(company)
            data["payment_term"] = get_payment_term(company)
            data["fulfillment_location"] = warehouse or get_warehouse(company)
        data.update(overrides)
        move = AccountMove.objects.create(**data)

        if is_invoice:
            for item in lines or []:
                cls.add_product_line(move, item)
        else:
            cls.add_entry_lines(move, lines, company)

        return cls._advance(move, state, user)

    # -- lines -------------------------------------------------------------- #
    @classmethod
    def add_entry_lines(cls, move, lines, company):
        if lines is None:
            lines = [
                (resolve_account(Role.ADJUSTMENT_EXPENSE, company=company), 100, 0),
                (resolve_account(Role.ADJUSTMENT_GAIN, company=company), 0, 100),
            ]
        total = Decimal("0")
        for account, debit, credit in lines:
            AccountMoveLine.objects.create(
                move=move, account=account, partner=move.partner,
                debit=to_decimal(debit), credit=to_decimal(credit),
                line_type=AccountMoveLine.LineType.PLAIN)
            total += to_decimal(debit)
        move.amount_total = move.amount_untaxed = total
        move.save(update_fields=["amount_total", "amount_untaxed"])

    @classmethod
    def add_product_line(cls, move, item):
        if isinstance(item, dict):
            data = dict(item)
        else:
            product, quantity, price = item
            data = {"product": product, "quantity": quantity, "price_unit": price}
        product = data["product"]
        data["quantity"] = to_decimal(data["quantity"])
        data["price_unit"] = to_decimal(data["price_unit"])
        data.setdefault("account", cls._product_account(product, move))
        data.setdefault("product_uom", product.uom)
        data.setdefault("description", product.name)
        return AccountMoveLine.objects.create(
            move=move, line_type=AccountMoveLine.LineType.PRODUCT, partner=move.partner, **data)

    @staticmethod
    def _product_account(product, move):
        """Product's own revenue/expense account, else a role-resolved one, else the adjustment account."""
        outgoing = move.move_type in OUT
        account = product.revenue_account if outgoing else product.expense_account
        if account:
            return account
        if not outgoing and product.product_type == "storable":
            # what a buyer would pick for a storable product: the inventory account
            account = resolve_account(Role.INVENTORY, company=move.company, product=product,
                                      required=False)
            if account:
                return account
        for name in (("REVENUE", "INCOME", "SALES") if outgoing else ("EXPENSE", "PURCHASE")):
            role = getattr(Role, name, None)
            if role is not None:
                account = resolve_account(role, company=move.company, product=product, required=False)
                if account:
                    return account
        fallback = Role.ADJUSTMENT_GAIN if outgoing else Role.ADJUSTMENT_EXPENSE
        return resolve_account(fallback, company=move.company)

    # -- state -------------------------------------------------------------- #
    @classmethod
    def _advance(cls, move, state, user):
        if state == "posted":
            if move.is_invoice:
                from accounting.services.invoice.invoice_post import post_invoice, post_refund_invoices
                if move.move_type in ("out_refund", "in_refund"):
                    post_refund_invoices(move, user)
                else:
                    post_invoice(move, user)
            else:
                move.post(user)
        move.refresh_from_db()
        return move