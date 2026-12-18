from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounting.models import AccountMove, Journal
from accounting.services import PeriodValidator
from accounting.services.account_move_services.shared.account_utils import (
    round2, make_move_line,
)
from accounting.services.account_resolver import resolve_account, Role


def inventory_adjustment_service(product, user, previous_quantity, current_quantity, location,
                                 *, stock_move=None, picking=None, company=None, value=None, unit_cost=None):
    """
    Post the shrinkage/gain journal entry for a stock quantity adjustment.

      loss : DR adjustment expense / CR inventory valuation
      gain : DR inventory valuation / CR adjustment gain

    `user` is a User (not a request). `value` is the ABSOLUTE value, company currency, that the
    adjustment move was valued at: read it with get_move_cost(move).value AFTER the picking was
    validated. That is the only correct figure under FIFO (the layers actually consumed) and it
    already reflects average / standard cost. `unit_cost` is the old per-unit fallback; with
    neither, product.product_cost is used and a missing cost raises.

    Returns the posted AccountMove, or None when there is nothing to book.
    Call inside the same transaction as the stock change.
    Do NOT use for cost-per-unit corrections -- use inventory_revaluation_service.
    """
    company = company or getattr(user, 'company', None)
    if company is None:
        raise ValidationError("Company could not be determined for this adjustment.")

    journals_map = company.get_journals_dict()

    date = timezone.localdate()
    PeriodValidator.validate_period(company, date)

    if current_quantity < 0:
        raise ValidationError("Inventory quantity cannot be negative.")
    if location.company_id != company.pk:
        raise ValidationError("Location does not belong to company.")

    quantity_difference = round2(current_quantity - previous_quantity)
    if quantity_difference == 0:
        return None

    if value is not None:
        value_difference = round2(value) if quantity_difference > 0 else -round2(value)
    else:
        cost = unit_cost if unit_cost is not None else product.product_cost
        if cost is None:
            raise ValidationError(f"Product '{product.name}' has no cost; set a cost before adjusting it.")
        value_difference = round2(quantity_difference * cost)
    if value_difference == 0:
        return None     # stock changed, but there is no value to book

    # Same resolver as receipts and deliveries, so every stock posting lands on the same accounts.
    inventory_account = resolve_account(Role.INVENTORY, company=company, product=product)

    gain = value_difference > 0
    offset_account = resolve_account(Role.ADJUSTMENT_GAIN if gain else Role.ADJUSTMENT_EXPENSE, company=company)

    journal =  journals_map.get("default_inventory_journal")

    if not journal:
        raise ValidationError("No inventory journal configured for this company.")

    amount = abs(value_difference)
    memo = (f"Inventory adjustment - {product.name} @ {location.name} "
            f"from {previous_quantity} to {current_quantity}")
    zero = Decimal("0")

    with transaction.atomic():
        move = AccountMove.objects.create(
            move_type=AccountMove.MoveType.ENTRY,
            issue_date=date,
            currency=company.currency,
            company=company,
            journal=journal,
            created_by=user,
            amount_total=amount,
            ref=picking.name if picking else '',
            narration=memo,
            origin_type='stock_picking' if picking else None,
            origin_id=picking.pk if picking else None,
        )

        if gain:
            inv_line = make_move_line(move=move, account=inventory_account, partner=None,
                                      debit=amount, credit=zero, date=date, memo=memo, foreign_currency=None)
            offset_line = make_move_line(move=move, account=offset_account, partner=None,
                                         debit=zero, credit=amount, date=date, memo=memo, foreign_currency=None)
        else:
            offset_line = make_move_line(move=move, account=offset_account, partner=None,
                                         debit=amount, credit=zero, date=date, memo=memo, foreign_currency=None)
            inv_line = make_move_line(move=move, account=inventory_account, partner=None,
                                      debit=zero, credit=amount, date=date, memo=memo, foreign_currency=None)

        if round2(inv_line.debit + offset_line.debit) != round2(inv_line.credit + offset_line.credit):
            raise ValidationError("Unbalanced inventory adjustment entry. This is a bug -- please report it.")

        if stock_move is not None:
            inv_line.stock_move = stock_move

        # Save unconditionally. save() inserts a new row or updates an existing one,
        # so this is correct whether or not make_move_line() already persisted them.
        inv_line.save()
        offset_line.save()

        move.post(user)          # assigns the journal sequence name; is_balanced() re-checked there

        if picking is not None:
            picking.account_move = move
            picking.save(update_fields=['account_move'])

    return move