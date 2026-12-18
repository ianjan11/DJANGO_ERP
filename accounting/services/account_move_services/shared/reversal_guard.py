from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError

from accounting.models import AccountMove, AccountMoveLine


def _assert_prior_lines_reversed(invoice):
    """
    The invoice already carries accounting lines (it was posted before).
    Allow posting again only if posted reversals fully cancel them.
    """
    Line = AccountMoveLine
    old_lines = invoice.lines.exclude(line_type=Line.LineType.PRODUCT)
    if not old_lines.exists():
        return  # first posting, nothing to validate

    reversals = AccountMove.objects.filter(
        reversal_of=invoice,
        state=AccountMove.State.POSTED,
    )
    if not reversals.exists():
        raise ValidationError(
            "This invoice already has accounting lines. Reverse it before posting again."
        )

    # Net debit - credit per (account, partner) across the invoice's
    # accounting lines and all posted reversal lines. Must be zero everywhere.
    net = defaultdict(lambda: Decimal("0"))

    for l in old_lines:
        net[(l.account_id, l.partner_id)] += l.debit - l.credit

    for l in Line.objects.filter(move__in=reversals).exclude(line_type=Line.LineType.PRODUCT):
        net[(l.account_id, l.partner_id)] += l.debit - l.credit

    unreversed = {k: v for k, v in net.items() if v != 0}
    if unreversed:
        raise ValidationError(
            "The existing accounting lines are not fully reversed "
            f"({len(unreversed)} account/partner combinations still carry a balance)."
        )