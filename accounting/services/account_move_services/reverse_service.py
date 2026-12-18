from datetime import date
from decimal import Decimal
from typing import Any
from django.core.exceptions import ValidationError
from django.db import transaction


REVERSAL_TYPE_MAP = {
    "out_invoice": "out_refund",
    "in_invoice":  "in_refund",
    "out_refund":  "out_invoice",
    "in_refund":   "in_invoice",
    "payment":     "payment",
}


def create_payload(
    ref: object,
    amount: object,
    source: object,
    reason: object,
    origin_type: object,
    origin_id: object,
) -> dict[str, Any]:
    return {
        "ref": ref,
        "amount": amount,
        "source": source,
        "reason": reason,
        "origin_type": origin_type,
        "origin_id": origin_id,
    }


def resolve_source(payload):

    from accounting.models import Payment,AccountMove

    source_map = {
        "move": AccountMove,
        "payment": Payment,
    }

    model = source_map.get(payload["source"])
    if not model:
        raise ValidationError(f"Unknown source type: {payload['source']}")

    try:
        return model.objects.get(pk=payload["origin_id"])
    except model.DoesNotExist:
        raise ValidationError(
            f"No {payload['source']} found for id '{payload['origin_id']}'."
        )

@transaction.atomic
def reverse_move(payload, user):

        from accounting.models import AccountMove, AccountMoveLine
        from accounting.services.Period_validators import PeriodValidator
        from accounting.services.reconciliation_service.reconciliation_service import ReconciliationService

        obj = resolve_source(payload)
        if not obj:
            return None

        cancel_date = date.today()
        PeriodValidator.validate_period(obj.company, cancel_date)

        journal = obj.journal
        if not journal:
            raise ValidationError("Journal not found.")

        if obj.move_type not in REVERSAL_TYPE_MAP:
            raise ValidationError(f"Cannot reverse move type '{obj.move_type}'.")

        move_lines = list(obj.lines.select_for_update())

        # ------------------------------------------------------------------
        # Release payments/credits matched against this move
        # ------------------------------------------------------------------
        reconcilable = [l for l in move_lines if l.account.allow_reconciliation]

        if obj.is_invoice:
            # Only the AR/AP control line carries payments. GDNI/GRNI clearing
            # lines are matched against delivery/receipt entries and are reversed
            # below with the rest of the move, so they must stay matched.
            release_ids = [l.id for l in reconcilable
                           if l.line_type == AccountMoveLine.LineType.RECEIVABLE]
        else:
            release_ids = [l.id for l in reconcilable]

        ReconciliationService(company=obj.company, user=user).unreconcile(
            release_ids, reconcile_date=cancel_date,
        )
        obj.refresh_from_db()

        move_name = journal.get_next_number()

        reversal_move = AccountMove.objects.create(
            move_type=REVERSAL_TYPE_MAP[obj.move_type],
            reversal_of=obj,
            reversal_reason=f"{payload['reason']}",
            issue_date=cancel_date,
            due_date=cancel_date,
            partner=obj.partner,
            currency=obj.currency,
            company=obj.company,
            journal=journal,
            ref=f"REV: {payload['ref']}",
            name=f"REV: {move_name}",
            amount_untaxed=obj.amount_untaxed,
            amount_tax=obj.amount_tax,
            amount_total=obj.amount_total,
            amount_residual=Decimal("0"),
            created_by=user,
            origin_type="account_move",
            origin_id=f"{payload['origin_id']}",
        )

        reversal_lines = []

        allowed_lines = obj.lines.all().exclude(line_type=AccountMoveLine.LineType.PRODUCT)

        for line in allowed_lines:
            reversal_lines.append(AccountMoveLine(
                move=reversal_move,
                account=line.account,
                partner=line.partner,
                debit=line.credit,
                credit=line.debit,
                original_amount=-(line.original_amount or Decimal("0")),
                foreign_currency=line.foreign_currency,
                date=cancel_date,
                memo=f"REV: {line.memo}",
                line_type=line.line_type,
                source_line_id=line.id,
                source_line=line
            ))

        for line in reversal_lines:
            line.full_clean()

        AccountMoveLine.objects.bulk_create(reversal_lines)
        reversal_move.post(user)

        obj.amount_residual = Decimal("0")
        obj.save(update_fields=["amount_residual"])

        return reversal_move

@transaction.atomic
def reverse_qty_invoiced(invoice):
    lines = list(
        invoice.lines
        .select_for_update()
    )

    for line in lines:
        instance = line.source_line

        if instance is None:
            continue


        previous_invoiced = instance.qty_invoiced or 0
        reversal_qty = line.quantity or 0

        if reversal_qty <= 0:
            raise ValidationError(
                "Reversal quantity must be greater than zero."
            )

        if reversal_qty > previous_invoiced:
            raise ValidationError(
                "Cannot reverse more than the currently invoiced quantity."
            )

        new_invoiced = previous_invoiced - reversal_qty

        instance.qty_invoiced = new_invoiced

        instance.save(
            update_fields=["qty_invoiced"]
        )
