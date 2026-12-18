"""
Opening stock valuation entry.

    Dr Inventory (one line per quant, tagged with the quant)
    Cr Opening Balance Equity (one line)

The entry is built from what the opening-stock service actually created: a list of
(quant, unit_cost) pairs. Quantity comes from the quant, cost from the opening row, so the
journal entry can never disagree with the stock that was written.

Only storable products with 'automated' valuation post accounting; 'manual' products record
cost and stock but post nothing (same rule as _post_valuation on StockPicking).
"""
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounting.models import AccountMove, AccountMoveLine, Journal
from accounting.services.Period_validators import PeriodValidator
from accounting.services.account_move_services.shared.account_utils import assert_same_company
from accounting.services.account_resolver import resolve_account, Role

ZERO = Decimal("0.00")
CENT = Decimal("0.01")


def _money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def resolve_opening_account(company):
    return resolve_account(Role.OPENING_BALANCE_EQUITY, company=company, required=True)


def resolve_inventory_account(company, product):
    # Same role the receipt / delivery valuations use.
    return resolve_account(Role.INVENTORY, company=company, product=product, required=True)


@transaction.atomic
def create_opening_stock_account_move(*, company, user, entries):
    """
    entries: iterable of (StockQuant, unit_cost) created by the opening stock service.
    Returns the posted AccountMove, or None if nothing needs posting (all manual valuation).
    """
    if not company or not company.currency:
        raise ValidationError("The company or its currency is not configured.")
    if not company.partner_id:
        raise ValidationError("Partner is not configured for this company.")

    entries = list(entries)
    if not entries:
        raise ValidationError("No opening inventory quants provided.")

    valuation_date = timezone.localdate()          # issue_date is a DateField
    PeriodValidator.validate_period(company, valuation_date)

    journal = Journal.objects.filter(company=company, type="INVENTORY").first()
    if not journal:
        raise ValidationError("No Inventory journal found for this company.")

    opening_account = resolve_opening_account(company)
    assert_same_company(opening_account, company, "Opening balance account")

    partner = company.partner

    # -- pass 1: work out every debit before touching the database ------------------------
    specs = []          # (quant, inventory_account, amount)
    for quant, unit_cost in entries:
        product = quant.product
        if product.product_type != "storable" or not product.posts_accounting:
            continue
        if quant.company_id != company.pk:
            raise ValidationError(f"{product.name}: quant belongs to another company.")
        if unit_cost is None or Decimal(unit_cost) <= 0:
            raise ValidationError(f"{product.name}: opening cost must be greater than zero.")
        if quant.quantity <= 0:
            raise ValidationError(f"{product.name}: opening quantity must be greater than zero.")

        inventory_account = resolve_inventory_account(company, product)
        assert_same_company(inventory_account, company, "Inventory account")

        amount = _money(quant.quantity * Decimal(unit_cost))
        if amount <= ZERO:
            raise ValidationError(f"{product.name}: opening inventory value rounds to zero.")
        specs.append((quant, inventory_account, amount))

    if not specs:
        return None      # nothing automated: cost and stock are recorded, no journal entry

    total = sum((amount for _, _, amount in specs), ZERO)

    # -- pass 2: header + lines ------------------------------------------------------------
    move = AccountMove.objects.create(
        move_type=AccountMove.MoveType.ENTRY,
        issue_date=valuation_date,
        company=company,
        currency=company.currency,
        currency_rate=Decimal("1.000000"),
        journal=journal,
        partner=partner,
        ref="Opening Inventory",
        created_by=user,
        origin_type="opening_stock",
    )

    lines = []
    for quant, account, amount in specs:                       # Dr Inventory, one per quant
        lot = f" [{quant.lot.name}]" if quant.lot_id else ""
        lines.append(AccountMoveLine(
            move=move, account=account, partner=partner, quant=quant,
            debit=amount, credit=ZERO, date=valuation_date,
            memo=f"Opening inventory: {quant.product.name}{lot} @ {quant.location.complete_name}",
            original_amount=amount, line_type=AccountMoveLine.LineType.PLAIN))

    lines.append(AccountMoveLine(                              # Cr Opening Balance Equity
        move=move, account=opening_account, partner=partner,
        debit=ZERO, credit=total, date=valuation_date,
        memo="Opening inventory balancing entry",
        original_amount=total, line_type=AccountMoveLine.LineType.PLAIN))

    total_debit = sum((l.debit for l in lines), ZERO)
    total_credit = sum((l.credit for l in lines), ZERO)
    if total_debit != total_credit:
        raise ValidationError(f"Unbalanced opening entry: DR {total_debit} != CR {total_credit}.")

    for line in lines:
        line.full_clean()
    AccountMoveLine.objects.bulk_create(lines)

    move.amount_total = move.amount_untaxed = total
    move.save(update_fields=["amount_total", "amount_untaxed"])
    move.post(user)          # is_balanced() check, journal number, state, posted_by/at
    return move