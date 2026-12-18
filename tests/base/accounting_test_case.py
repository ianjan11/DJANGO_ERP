from decimal import Decimal

from django.db.models import Sum

from accounting.models import AccountMove, AccountMoveLine
from accounting.services.account_resolver import Role, resolve_account
from tests.base.stock_test_case import StockTestCase
from tests.factories.account_move_factory import AccountMoveFactory
from tests.factories.purchase_order_factory import PurchaseOrderFactory
from tests.factories.sales_order_factory import SalesOrderFactory
from tests.factories.stock_quant_factory import StockQuantFactory
from tests.factories.stock_picking_factory import StockPickingFactory

ZERO = Decimal("0")
PRODUCT = AccountMoveLine.LineType.PRODUCT


class AccountingTestCase(StockTestCase):
    """
    Real valuation + real invoice posting. One automated-valuation storable product whose cost
    comes from ProductFactory (self.cost). Sales price is self.price; PO price = product cost,
    so receipts and bills carry no price variance.

    Sign convention for net(): debit - credit over POSTED lines, whatever the account's group.
    """
    patch_valuation = False
    price = Decimal("100.00")

    def setUp(self):
        super().setUp()
        self.product.inventory_valuation = "automated"
        self.product.save(update_fields=["inventory_valuation"])
        self.cost = self.product.product_cost
        self.assertIsNotNone(self.cost, "ProductFactory must set product_cost")

        r = lambda role: resolve_account(role, company=self.company, product=self.product)
        self.inventory, self.grni, self.gdni = r(Role.INVENTORY), r(Role.STOCK_INPUT), r(Role.STOCK_OUTPUT)
        self.cogs, self.revenue = r(Role.COGS), r(Role.REVENUE)
        # Role.EXPENSE resolves only from an expense account set on the product itself, which
        # ProductFactory does not set, so it is optional here (None when not configured).
        self.expense = resolve_account(
            Role.EXPENSE, company=self.company, product=self.product, required=False)

    # -- invoicing policy --------------------------------------------------- #
    def bill_on_ordered_quantities(self, product=None):
        """Product.purchase_method defaults to 'receive' (bill only what was received), which
        post_invoice enforces via mark_qty_invoiced. Switch to 'purchase' to bill ahead of receipt."""
        product = product or self.product
        product.purchase_method = "purchase"
        product.save(update_fields=["purchase_method"])

    def invoice_on_delivered_quantities(self, product=None):
        product = product or self.product
        product.sales_invoicing_method = "delivery"
        product.save(update_fields=["sales_invoicing_method"])

    # -- money -------------------------------------------------------------- #
    def value(self, qty):
        return (Decimal(qty) * self.cost).quantize(Decimal("0.01"))

    def assertMoney(self, actual, expected, msg=None):
        self.assertAlmostEqual(Decimal(actual), Decimal(expected), delta=Decimal("0.02"), msg=msg)

    def net(self, account):
        agg = AccountMoveLine.objects.filter(
            account=account, move__company=self.company, move__state=AccountMove.State.POSTED,
        ).aggregate(d=Sum("debit"), c=Sum("credit"))
        return (agg["d"] or ZERO) - (agg["c"] or ZERO)

    def ar(self, partner=None):
        return resolve_account(Role.RECEIVABLE, company=self.company, partner=partner)

    def ap(self, partner=None):
        return resolve_account(Role.PAYABLE, company=self.company, partner=partner)

    # -- move helpers ------------------------------------------------------- #
    def gl(self, move, account):
        """Accounting (non-product) lines of `move` on `account`."""
        return move.lines.exclude(line_type=PRODUCT).filter(account=account)

    def assert_posted(self, move):
        move.refresh_from_db()
        self.assertEqual(move.state, AccountMove.State.POSTED)
        self.assertTrue(move.is_balanced(), f"{move} is not balanced")
        return move

    def assert_ledger_sane(self):
        for move in AccountMove.objects.filter(company=self.company, state=AccountMove.State.POSTED):
            self.assertTrue(move.is_balanced(), f"{move} is not balanced")
            for line in move.lines.select_related("account"):
                self.assertFalse(line.debit and line.credit, f"{line} has debit and credit")
                self.assertEqual(line.account.company_id, self.company.pk)

    # -- stock documents ---------------------------------------------------- #
    def stock_up(self, qty=20):
        return StockQuantFactory.create(product=self.product, location=self.stock, quantity=qty)

    def sale(self, qty=5, price=None):
        order = SalesOrderFactory.create(
            company=self.company, user=self.user, lines=[(self.product, qty, price or self.price)])
        return order, order.lines.get()

    def purchase(self, qty=10):
        order = PurchaseOrderFactory.create(
            company=self.company, user=self.user, lines=[(self.product, qty)])
        return order, order.lines.get()

    def _picking(self, kind, qty, link_field, link, order_field, order, **move_extra):
        return StockPickingFactory.create(
            company=self.company, kind=kind, state="done", user=self.user,
            partner=order.partner, **{order_field: order},
            moves=[{"product": self.product, "quantity": qty, link_field: link, **move_extra}])

    def deliver(self, order, line, qty):
        return self._picking("delivery", qty, "sale_line", line, "sales_order", order)

    def receive(self, order, line, qty):
        return self._picking("receipt", qty, "purchase_line", line, "purchase_order", order)

    def sales_return(self, order, line, qty, original_move):
        return self._picking("customer_return", qty, "sale_line", line, "sales_order", order,
                             origin_returned_move=original_move)

    def purchase_return(self, order, line, qty, original_move):
        return self._picking("supplier_return", qty, "purchase_line", line, "purchase_order", order,
                             origin_returned_move=original_move)

    # -- accounting documents ---------------------------------------------- #
    def customer_invoice(self, qty=5, line=None, order=None, price=None,
                         move_type="out_invoice", state="posted", product=None, **extra):
        item = {"product": product or self.product, "quantity": qty,
                "price_unit": price or self.price}
        if line is not None:
            item["source_line"] = line
        return AccountMoveFactory.create(
            self.company, move_type=move_type, lines=[item], user=self.user, state=state,
            partner=order.partner if order else None, **extra)

    def vendor_bill(self, qty=10, line=None, order=None, price=None,
                    move_type="in_invoice", state="posted", product=None, account=None, **extra):
        item = {"product": product or self.product, "quantity": qty,
                "price_unit": price or self.cost}
        if account is not None:
            item["account"] = account
        if line is not None:
            item["source_line"] = line
        return AccountMoveFactory.create(
            self.company, move_type=move_type, lines=[item], user=self.user, state=state,
            partner=order.partner if order else None, **extra)