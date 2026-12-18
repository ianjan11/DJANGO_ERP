from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction

from accounting.services.account_resolver import resolve_account, Role
from accounting.models import AccountMove, AccountMoveLine, Journal
from accounting.services.Period_validators import PeriodValidator
from accounting.services.account_move_services.shared.account_utils import (
    assert_same_company)
from accounting.services.account_move_services.shared.invoice.clearing import source_ref
from core.services.currency_exchange_service import _get_rate
from inventory.models import StockPicking
from inventory.services.cost_and_valuation.valuation_and_costing_service import (
    Direction, assert_lines_match, get_picking_cost, get_receipt_unit_cost_document)

ZERO = Decimal("0.00")
CENT = Decimal("0.01")


def _money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def _as_date(value):
    return value.date() if hasattr(value, "date") else value

@transaction.atomic
def create_valuation_for_incoming_picking(picking, user):
    """
    Dr Inventory Asset                   what the stock was valued at (StockMove.unit_cost)
    Dr / Cr Purchase Price Difference    PO cost - stock cost, standard-cost products only
    Cr Stock Input / GRNI                the PO cost (PO-backed), OR the stock cost (no PO, but the
                                         goods come from a supplier location)
       OR Inventory Adjustment / Opening Balance   (any other no-PO receipt: opening stock, gains)

    Counterpart rule (mirrors Odoo: decided by the SOURCE LOCATION, not by whether a PO exists):
      * PO line on the move                 -> GRNI, tagged with the PO line (auto-cleared by the bill)
      * no PO line, source usage 'supplier' -> GRNI, untagged. The vendor bill also debits GRNI
                                               untagged; the accountant reconciles the two by hand.
      * anything else                       -> Inventory Adjustment (unchanged)

    Inventory is debited here and only here. The vendor bill debits GRNI for automated storable
    products, so the goods are capitalised exactly once whichever document comes first.

    Cost is read from the moves, never recomputed here: move_valuation recorded it when the picking
    was validated. For average and FIFO products the stock cost IS the PO cost, so there is no
    variance and the entry is the same as before. For a standard-cost product the stock sits at the
    standard and the difference to the PO cost goes to the price-difference account.
    """
    picking = (
        StockPicking.objects.select_for_update()
        .get(pk=picking.pk)
    )

    if picking.account_move_id:
        return picking.account_move
    if picking.status != "COMPLETED":
        raise ValidationError("Only a completed incoming picking can be valued.")

    company = picking.company
    if not company or not company.currency:
        raise ValidationError("The picking's company or its currency is not configured.")
    company_currency = company.currency

    raw_date = picking.date_done or picking.created_at
    if not raw_date:
        raise ValidationError(f"Incoming picking '{picking}' has no valuation date.")
    valuation_date = _as_date(raw_date)
    PeriodValidator.validate_period(company, valuation_date)

    journal = Journal.objects.filter(company=company, type="INVENTORY").first()
    if not journal:
        raise ValidationError("No Inventory journal found for this company.")

    # Recorded cost per move. Raises if a move was never valued.
    costs = get_picking_cost(picking, Direction.INCOMING)

    # Picking-level: did the goods come from a vendor? (match the value to your StockLocation.Usage enum)
    from_supplier = (
        picking.source_location_id is not None
        and picking.source_location.usage == "supplier"
    )

    entries = []   # one dict per valued move
    currencies = set()
    purchase_orders = {}

    for cost in costs:
        stock_move = cost.move
        product = stock_move.product
        if product.product_type != "storable" or product.get_valuation_method() != "automated":
            continue
        if cost.kind not in ("receipt", "adjustment"):
            raise ValidationError(
                f"Stock move {stock_move.pk} is a {cost.kind.replace('_', ' ')}; "
                "it cannot be valued as a vendor receipt.")

        inventory_account = _get_inventory_account(product)
        if not inventory_account:
            raise ValidationError(f"Product '{product.name}' has no inventory account.")
        assert_same_company(inventory_account, company, "Inventory account")

        purchase_line = stock_move.purchase_line

        if purchase_line and purchase_line.purchase_order:
            # ==========================================
            # PATH A: PO-BACKED VENDOR RECEIPT
            # ==========================================
            cp_kind = "po"
            purchase_order = purchase_line.purchase_order
            if purchase_order.company_id != company.pk:
                raise ValidationError(f"Purchase order for '{product.name}' belongs to a different company.")
            purchase_orders[purchase_order.pk] = purchase_order

            counterpart_account = _get_stock_input_account(product)  # GRNI (Liability)
            if not counterpart_account:
                raise ValidationError(f"Product '{product.name}' has no Stock Input / GRNI account.")
            if not counterpart_account.allow_reconciliation:
                raise ValidationError(f"Stock Input account '{counterpart_account.name}' must allow reconciliation.")
            assert_same_company(counterpart_account, company, "Stock Input account")

            # PO-currency amount, only for the GRNI line's original_amount / foreign currency.
            unit_doc, currency = get_receipt_unit_cost_document(stock_move)
            unit_doc = Decimal(str(unit_doc))
            if unit_doc < 0:
                raise ValidationError(f"Purchase cost for '{product.name}' cannot be negative.")
            currencies.add(currency or company_currency)
            doc_amount = _money(unit_doc * cost.quantity)
            # Company-currency GRNI amount = value + variance, so the entry balances by construction.
            grni_amount = cost.document_value if cost.document_value is not None else cost.value
            po_line = purchase_line

        elif from_supplier and cost.kind == "receipt":
            # ==========================================
            # PATH B1: NO-PO RECEIPT FROM A SUPPLIER LOCATION
            # GRNI, untagged. Reconciled manually by the accountant against the vendor bill.
            # ==========================================
            cp_kind = "supplier"
            if not picking.partner_id:
                raise ValidationError(
                    f"Receipt '{picking}' comes from a supplier location but has no partner; "
                    "it cannot be matched to a vendor bill.")
            counterpart_account = _get_stock_input_account(product)
            if not counterpart_account:
                raise ValidationError(f"Product '{product.name}' has no Stock Input / GRNI account.")
            if not counterpart_account.allow_reconciliation:
                raise ValidationError(f"Stock Input account '{counterpart_account.name}' must allow reconciliation.")
            assert_same_company(counterpart_account, company, "Stock Input account")
            currencies.add(company_currency)
            doc_amount = grni_amount = cost.value
            po_line = None

        else:
            # ==========================================
            # PATH B2: OPENING STOCK / ADJUSTMENT (NO PO, NOT FROM A SUPPLIER)
            # ==========================================
            cp_kind = "adjustment"
            counterpart_account = _get_inventory_adjustment_account(product)
            if not counterpart_account:
                raise ValidationError(f"Product '{product.name}' has no Inventory Adjustment / Counterpart account.")
            assert_same_company(counterpart_account, company, "Counterpart account")
            currencies.add(company_currency)
            doc_amount = grni_amount = cost.value
            po_line = None

        assert_lines_match(cost)

        if cost.value == ZERO and grni_amount == ZERO:
            continue

        price_diff_account = None
        if cost.variance != ZERO:
            price_diff_account = _get_price_difference_account(product)
            if not price_diff_account:
                raise ValidationError(
                    f"Product '{product.name}' has no Price Difference account, but its receipt cost "
                    f"differs from the standard cost by {cost.variance}.")
            assert_same_company(price_diff_account, company, "Price difference account")

        entries.append({
            "inventory_account": inventory_account, "counterpart_account": counterpart_account,
            "stock_amount": cost.value, "grni_amount": grni_amount, "doc_amount": doc_amount,
            "variance": cost.variance, "price_diff_account": price_diff_account, "po_line": po_line,
            "cp_kind": cp_kind,
        })

    if not entries:
        raise ValidationError(f"Incoming picking '{picking}' has no stock-tracked quantities to value.")

    non_company_currencies = {c for c in currencies if c != company_currency}
    if len(non_company_currencies) > 1:
        raise ValidationError("Receipt mixes multiple purchase currencies. Split the receipt before valuation.")

    purchase_currency = non_company_currencies.pop() if non_company_currencies else company_currency
    is_foreign = purchase_currency != company_currency
    foreign_currency = purchase_currency if is_foreign else None

    # -- Exchange rate: header only. Every company-currency amount above came from the recorded cost.
    if is_foreign:
        rate = _get_rate(company=company, currency=purchase_currency, date=valuation_date)
        if not rate or Decimal(str(rate)) <= 0:
            raise ValidationError(f"No valid exchange rate found for {purchase_currency} on {valuation_date}.")
        rate = Decimal(str(rate))
    else:
        rate = Decimal("1.000000")

    # -- Aggregate -----------------------------------------------------------
    inv = defaultdict(Decimal)                          # inventory account pk -> stock value
    counterpart = defaultdict(lambda: [ZERO, ZERO])     # (account pk, PO line pk | None) -> [PO currency, company]
    price_diff = defaultdict(Decimal)                   # price-difference account pk -> signed variance (+ = debit)
    inv_acc, cp_meta, pd_acc = {}, {}, {}
    kinds = set()
    for e in entries:
        inv[e["inventory_account"].pk] += e["stock_amount"]
        inv_acc[e["inventory_account"].pk] = e["inventory_account"]
        key = (e["counterpart_account"].pk, e["po_line"].pk if e["po_line"] else None)
        counterpart[key][0] += e["doc_amount"]
        counterpart[key][1] += e["grni_amount"]
        cp_meta[key] = (e["counterpart_account"], e["po_line"], e["cp_kind"])
        kinds.add(e["cp_kind"])
        if e["variance"] != ZERO:
            price_diff[e["price_diff_account"].pk] += e["variance"]
            pd_acc[e["price_diff_account"].pk] = e["price_diff_account"]

    total_debit = sum(inv.values(), ZERO) + sum((v for v in price_diff.values() if v > 0), ZERO)
    total_credit = (sum((v[1] for v in counterpart.values()), ZERO)
                    + sum((-v for v in price_diff.values() if v < 0), ZERO))
    if total_debit != total_credit:
        raise ValidationError(f"Unbalanced incoming valuation: DR {total_debit} != CR {total_credit}.")
    if total_debit <= ZERO:
        raise ValidationError("Incoming picking valuation must be greater than zero.")

    # Partner is optional for adjustments (no vendor attached); required above for supplier no-PO GRNI.
    partner = picking.partner or (next(iter(purchase_orders.values())).partner if purchase_orders else None)

    # Only a receipt made up purely of opening-stock / adjustment moves is a "direct receipt".
    is_direct_receipt = kinds == {"adjustment"}
    ref_text = f"Direct receipt valuation: {picking}" if is_direct_receipt else f"Stock receipt valuation: {picking}"

    move = AccountMove.objects.create(
        move_type="entry",
        issue_date=valuation_date,
        company=company,
        currency=company_currency,
        currency_rate=rate if is_foreign else Decimal("1.000000"),
        journal=journal,
        partner=partner,
        ref=ref_text,
        created_by=user,
        origin_type="receiving",
        origin_id=picking.pk,
    )

    lines = []
    for acc_id, amount in inv.items():                  # Dr Inventory: company-currency leg, no FX stamp
        lines.append(AccountMoveLine(
            move=move, account=inv_acc[acc_id], debit=amount, credit=ZERO, date=valuation_date,
            memo=f"Goods received: {picking}", foreign_currency=None,
            original_amount=amount, line_type=AccountMoveLine.LineType.PLAIN))

    for acc_id, variance in price_diff.items():         # Dr / Cr Purchase price difference
        if variance == ZERO:
            continue
        lines.append(AccountMoveLine(
            move=move, account=pd_acc[acc_id],
            debit=variance if variance > 0 else ZERO, credit=-variance if variance < 0 else ZERO,
            date=valuation_date, memo=f"Purchase price difference: {picking}", foreign_currency=None,
            original_amount=abs(variance), line_type=AccountMoveLine.LineType.PLAIN))

    memo_by_kind = {
        "po": f"GRNI for receipt: {picking}",
        "supplier": f"GRNI for receipt (no PO, reconcile with vendor bill): {picking}",
        "adjustment": f"Opening / adjustment counterpart for: {picking}",
    }
    for key, (doc, comp) in counterpart.items():        # Cr GRNI (one line per PO line) / Adjustment
        c_acc, po_line, cp_kind = cp_meta[key]
        lines.append(AccountMoveLine(
            move=move, account=c_acc, partner=partner, debit=ZERO, credit=comp,
            date=valuation_date,
            memo=memo_by_kind[cp_kind],
            foreign_currency=foreign_currency if cp_kind == "po" and is_foreign else None,
            original_amount=doc, line_type=AccountMoveLine.LineType.PLAIN,
            **(source_ref(po_line) if po_line else {})))

    for line in lines:
        line.full_clean()
    AccountMoveLine.objects.bulk_create(lines)

    move.amount_total = move.amount_untaxed = move.amount_residual = total_debit
    move.save(update_fields=["amount_total", "amount_untaxed", "amount_residual"])
    move.post(user)

    picking.account_move = move
    picking.save(update_fields=["account_move"])
    return move

def _get_inventory_account(product):
    return resolve_account(Role.INVENTORY, company=product.company, product=product)

def _get_stock_input_account(product):
    return resolve_account(Role.STOCK_INPUT, company=product.company, product=product)

def _get_inventory_adjustment_account(product):
    return resolve_account(Role.ADJUSTMENT_GAIN, company=product.company)

def _get_price_difference_account(product):
    """Role.PRICE_DIFFERENCE if your resolver has one, else the category's price-difference account."""
    role = getattr(Role, "PRICE_DIFFERENCE", None)
    if role is not None:
        return resolve_account(role, company=product.company, product=product, required=False)
    return product.category.get_price_difference_account() if product.category_id else None