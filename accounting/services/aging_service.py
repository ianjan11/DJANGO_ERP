# accounting/services/aging_service.py
from datetime import date
from decimal import Decimal

from django.core.paginator import Paginator
from django.db.models import DecimalField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce

from accounting.models import AccountMoveLine, PartialReconcile, AccountMove

BUCKETS = [
    ('current',   'Current', 0,  0),
    ('b_1_30',    '1-30',    1,  30),
    ('b_31_60',   '31-60',   31, 60),
    ('b_61_90',   '61-90',   61, 90),
    ('b_91_plus', '91+',     91, None),
]

ZERO = Decimal('0')
PAGE_SIZE = 10
MONEY = DecimalField(max_digits=18, decimal_places=2)

# ADAPT: I still haven't seen accounting.Account. This must select ONLY the
# receivable / payable control accounts (not GRNI/GDNI clearing accounts, which
# are also reconcilable). Replace the field/values with your Account model's.
PARTNER_ACCOUNT_FILTERS = {
    'customer': Q(account__internal_type='receivable'),
    'supplier': Q(account__internal_type='payable'),
}

AccountMove_ENTRY = AccountMove.MoveType.ENTRY


def _empty_buckets():
    return {key: ZERO for key, *_ in BUCKETS}


def _assign_bucket(days_overdue: int) -> str:
    if days_overdue <= 0:    return 'current'
    elif days_overdue <= 30: return 'b_1_30'
    elif days_overdue <= 60: return 'b_31_60'
    elif days_overdue <= 90: return 'b_61_90'
    else:                    return 'b_91_plus'


def _reconciled_subquery(side: str, as_of: date):
    """Sum of PartialReconcile.amount for this line on `side`
    ('debit_line' or 'credit_line'), dated on or before as_of."""
    qs = (
        PartialReconcile.objects
        .filter(**{side: OuterRef('pk')}, date__lte=as_of)
        .values(side)
        .annotate(total=Sum('amount'))
        .values('total')
    )
    return Coalesce(Subquery(qs, output_field=MONEY), Value(ZERO), output_field=MONEY)


def _line_residual(line, partner_type: str) -> Decimal:
    """Signed open amount: positive = outstanding balance, negative = credit
    (unapplied payment, credit note, refund)."""
    raw = line.debit - line.credit
    open_abs = max(abs(raw) - line.reconciled_debit - line.reconciled_credit, ZERO)
    signed = open_abs if raw > 0 else -open_abs
    return signed if partner_type == 'customer' else -signed





def get_aging_report(company, request, partner_type: str, as_of: date = None):
    search_partner = request.GET.get("search_partner", "").strip()
    as_of = as_of or date.today()

    lines = (
        AccountMoveLine.objects
        .filter(
            PARTNER_ACCOUNT_FILTERS[partner_type],
            move__company=company,
            move__state='posted',
        )
        .exclude(debit=0, credit=0)
        .annotate(
            effective_date=Coalesce('date', 'move__issue_date'),
            reconciled_debit=_reconciled_subquery('debit_line', as_of),
            reconciled_credit=_reconciled_subquery('credit_line', as_of),
        )
        .filter(effective_date__lte=as_of)
        .select_related('partner', 'move', 'move__partner', 'move__currency')
        .order_by('move__due_date', 'effective_date', 'pk')
    )

    if search_partner:
        lines = lines.filter(
            Q(partner__name__icontains=search_partner)
            | Q(partner__isnull=True, move__partner__name__icontains=search_partner)
        )

    partner_map = {}

    for line in lines:
        residual = _line_residual(line, partner_type)
        if residual == ZERO:
            continue

        move = line.move
        partner = line.partner or move.partner        # line partner, else document partner
        pid = partner.pk if partner else None

        # Opening balances normally have no due date: age from the line date.
        due_date = move.due_date or line.effective_date
        days_overdue = (as_of - due_date).days
        bucket = _assign_bucket(days_overdue)

        row = partner_map.setdefault(pid, {
            'partner_id':   pid,
            'partner_name': partner.name if partner else '— (no partner)',
            **_empty_buckets(),
            'total':    ZERO,
            'invoices': [],
        })

        row[bucket] += residual
        row['total'] += residual
        row['invoices'].append({
            'id':           move.id,
            'line_id':      line.id,
            'name':         move.name or f'Draft #{move.pk}',
            'label':        line.memo or line.description or '',
            'date':         line.effective_date,
            'due_date':     due_date,
            'days_overdue': max(days_overdue, 0),
            'currency':     move.currency.symbol if move.currency else '',
            'amount_total': abs(line.debit - line.credit),
            'residual':     residual,
            'bucket':       bucket,
            'move_type':    move.move_type,
            'is_opening':   move.move_type == AccountMove_ENTRY,
        })

    partners = sorted(partner_map.values(), key=lambda r: r['partner_name'])

    totals = _empty_buckets()
    totals['total'] = ZERO
    for row in partners:
        for key, *_ in BUCKETS:
            totals[key] += row[key]
        totals['total'] += row['total']

    page_obj = Paginator(partners, PAGE_SIZE).get_page(request.GET.get('page'))

    return {
        'as_of':        as_of,
        'partner_type': partner_type,
        'partners':     page_obj,
        'totals':       totals,
        'buckets':      BUCKETS,
    }