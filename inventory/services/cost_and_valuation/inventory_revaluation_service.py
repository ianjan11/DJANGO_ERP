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

def inventory_revaluation_service(product, user, previous_valuation, current_valuation, *, company=None):
    """
    Post the gain/expense journal entry for an inventory cost revaluation.

      gain : DR inventory valuation / CR revaluation gain
      loss : DR revaluation expense / CR inventory valuation

    `user` is a User (not a request).
    Returns the posted AccountMove, or None when there is no change in valuation.
    Call inside the same transaction as the cost change.
    """
    company = company or getattr(user, 'company', None)
    if company is None:
        raise ValidationError("Company could not be determined for this revaluation.")

    journals_map = company.get_journals_dict()

    date = timezone.localdate()
    PeriodValidator.validate_period(company, date)

    diff = round2(current_valuation - previous_valuation)
    if diff == 0:
        return None

    # Same resolver as receipts and deliveries, so every stock posting lands on the same accounts.
    inventory_account = resolve_account(Role.INVENTORY, company=company, product=product)

    gain = diff > 0
    offset_account = resolve_account(Role.REVALUATION_GAIN if gain else Role.REVALUATION_EXPENSE, company=company)

    journal =  journals_map.get("default_inventory_journal")

    if not journal:
        raise ValidationError("No inventory journal configured for this company.")

    amount = abs(diff)
    memo = (
        f"Inventory cost revaluation - {product.name} "
        f"from {previous_valuation} to {current_valuation}"
    )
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
            ref='',
            narration=memo,
            origin_type='product_revaluation',
            origin_id=product.pk,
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
            raise ValidationError("Unbalanced inventory revaluation entry. This is a bug -- please report it.")

        inv_line.save()
        offset_line.save()

        move.post(user)  # Assigns sequence name and validates balance via accounting engine

    return move