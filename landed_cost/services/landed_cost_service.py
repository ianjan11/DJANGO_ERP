"""inventory/services/cost_and_valuation/landed_cost_service.py

confirm_landed_cost(): spreads the lines' total over the moves of the chosen receipts, then
  FIFO     : the part still on hand goes into the receipt layer's remaining_value (plus a
             zero-quantity REVALUATION layer as audit row); the sold part is expensed.
  average  : the on-hand part moves product_cost (ProductCosting row); the rest is expensed.
             Which units are "on hand" is unknowable under AVCO, so on-hand stock is assumed to
             come from the newest receipts first.
  standard : cost never changes; the whole amount is a price variance.
One entry:  Dr Inventory / Dr COGS / Dr Price Difference    Cr each line's account.

Only completed vendor receipts of storable, automated-valuation products take part; other moves
on the picking are ignored. Lock order: landed cost -> products (pk order) -> layers -> quants.
A confirmed landed cost is not cancellable: correct it with a new one using negative lines.
"""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounting.models import AccountMove
from accounting.services.Period_validators import PeriodValidator
from accounting.services.account_move_services.shared.account_utils import (
    assert_same_company, make_move_line, round2,
)
from accounting.services.account_resolver import Role, resolve_account
from core.services.currency_exchange_service import _get_rate
from landed_cost.models import (                      # adjust: wherever these models are exported
    LandedCost, LandedCostAllocations,
)
from inventory.models import  Product, ProductCosting, StockMove, StockValuationLayer
from inventory.services.cost_and_valuation import fifo_valuation as fifo
from inventory.services.cost_and_valuation.move_valuation import (
    AVERAGE, FIFO, STANDARD, _qty, classify_move,
)

ZERO = Decimal('0')
Q2 = Decimal('0.01')
Q4 = Decimal('0.0001')


@dataclass
class _Plan:
    move: StockMove
    product: Product
    amount: Decimal                 # company currency
    inventory: Decimal = ZERO       # capitalised
    expensed: Decimal = ZERO        # COGS, or Price Difference for standard cost


@transaction.atomic
def confirm_landed_cost(landed_cost_id, user):
    lc = (LandedCost.objects.select_for_update(of=('self',))
          .select_related('company', 'currency', 'journal').get(pk=landed_cost_id))
    if lc.state != 'draft':
        raise ValidationError('Only a draft landed cost can be confirmed.')
    company = lc.company
    PeriodValidator.validate_period(company, lc.date)

    # ---- lines -> company currency ------------------------------------------------------
    lines = list(lc.lines.select_related('account'))
    if not lines:
        raise ValidationError('Add at least one cost line.')
    rate = _rate(lc)
    line_amounts = []
    for line in lines:
        assert_same_company(line.account, company, 'Landed cost account')
        line_amounts.append((line, round2(line.amount * rate)))
    total = sum((a for _l, a in line_amounts), ZERO)
    if total == 0:
        raise ValidationError('The cost lines add up to zero.')

    # ---- eligible receipt moves -------------------------------------------------------
    if lc.receipts.exclude(picking__status='COMPLETED').exists():
        raise ValidationError('Every receipt must be completed before its landed cost is confirmed.')
    moves = []
    for m in (StockMove.objects
              .filter(picking__landed_costs__landed_cost=lc, status=StockMove.Status.COMPLETED)
              .select_related('product', 'product__company', 'product__category',
                              'source_location', 'dest_location', 'picking')
              .order_by('id')):
        kind, _sign = classify_move(m)
        p = m.product
        if kind != 'receipt' or p.product_type != 'storable' or not p.posts_accounting:
            continue
        if m.unit_cost is None:
            raise ValidationError(f'Move {m.pk} has not been valued yet.')
        moves.append(m)
    if not moves:
        raise ValidationError('No vendor receipt move of an automated-valuation storable product '
                              'on the chosen receipts.')

    # ---- allocate -----------------------------------------------------------------------
    plans = [_Plan(m, m.product, amt)
             for m, amt in zip(moves, _split(total, _weights(lc.allocation_method, moves)))]
    by_product = defaultdict(list)
    for pl in plans:
        by_product[pl.product.pk].append(pl)

    # ---- decide (reads only) -------------------------------------------------------------
    products, layers, averages = {}, {}, {}
    for pid in sorted(by_product):                                   # pk order: no deadlocks
        product = products[pid] = Product.objects.select_for_update().get(pk=pid)
        items = by_product[pid]
        for pl in items:
            pl.product = product
        if product.costing_method == STANDARD:
            for pl in items:
                pl.expensed = pl.amount
        elif product.costing_method == FIFO:
            _plan_fifo(items, layers)
        elif product.costing_method == AVERAGE:
            averages[pid] = _plan_average(product, items)
        else:
            raise ValidationError(f'{product.name}: unknown costing method.')

    # ---- ONE journal entry ---------------------------------------------------------------
    debit_book = defaultdict(Decimal)          # account pk -> signed (debit positive)
    accounts = {}
    for pl in plans:
        if pl.inventory:
            _book(debit_book, accounts, resolve_account(Role.INVENTORY, company=company, product=pl.product),
                  pl.inventory)
        if pl.expensed:
            role = Role.PRICE_DIFFERENCE if pl.product.costing_method == STANDARD else Role.COGS
            _book(debit_book, accounts, resolve_account(role, company=company, product=pl.product),
                  pl.expensed)

    memo = f'Landed cost {lc.name}'
    move = AccountMove.objects.create(
        move_type=AccountMove.MoveType.ENTRY, issue_date=lc.date, currency=company.currency,
        company=company, journal=lc.journal, created_by=user, amount_total=abs(total), ref=lc.name,
        narration=memo, origin_type='landed_cost', origin_id=lc.pk)

    entry = []
    for acc_id, signed in debit_book.items():
        if signed:
            entry.append(make_move_line(
                move=move, account=accounts[acc_id], partner=None,
                debit=signed if signed > 0 else ZERO, credit=-signed if signed < 0 else ZERO,
                date=lc.date, memo=memo, foreign_currency=None))
    foreign = lc.currency if lc.currency_id != company.currency_id else None
    for line, amt in line_amounts:
        entry.append(make_move_line(
            move=move, account=line.account, partner=None,
            debit=-amt if amt < 0 else ZERO, credit=amt if amt > 0 else ZERO,
            date=lc.date, memo=line.description or memo, foreign_currency=foreign,
            original_amount=abs(line.amount)))
    if round2(sum(l.debit for l in entry)) != round2(sum(l.credit for l in entry)):
        raise ValidationError('Unbalanced landed cost entry. This is a bug -- please report it.')
    for l in entry:
        l.save()
    move.post(user)

    # ---- apply (writes) ------------------------------------------------------------------
    for pid in sorted(by_product):
        product, items = products[pid], by_product[pid]
        if product.costing_method == FIFO:
            for pl in items:
                _apply_fifo(product, pl, layers[pl.move.pk], lc, move)
            fifo.sync_product_cost(product)
        elif product.costing_method == AVERAGE:
            _apply_average(product, items, averages[pid], lc, move, user)

    for pl in plans:
        LandedCostAllocations.objects.create(
            landed_cost=lc, stock_move=pl.move, product=pl.product, lot_id=pl.move.lot_id,
            quantity=_qty(pl.move), additional_value=pl.amount,
            inventory_value=pl.inventory, cogs_value=pl.expensed)

    lc.state, lc.confirmed_at, lc.account_move, lc.currency_rate = 'confirmed', timezone.now(), move, rate
    lc.save(update_fields=['state', 'confirmed_at', 'account_move', 'currency_rate'])
    return lc


# --------------------------------------------------------------------------- #
# Allocation
# --------------------------------------------------------------------------- #
def _rate(lc):
    if lc.currency_id == lc.company.currency_id:
        return Decimal('1')
    rate = _get_rate(company=lc.company, currency=lc.currency, date=lc.date)
    if not rate or Decimal(str(rate)) <= 0:
        raise ValidationError(f'No valid exchange rate for {lc.currency} on {lc.date}.')
    return Decimal(str(rate))


def _weights(method, moves):
    out = []
    for m in moves:
        qty, p = _qty(m), m.product
        if method == 'value':
            w = qty * Decimal(str(m.unit_cost))
        elif method == 'quantity':
            w = qty
        elif method in ('weight', 'volume'):
            per_unit = getattr(p, method)
            if per_unit is None:
                raise ValidationError(f'{p.name} has no {method}; set it or allocate another way.')
            w = qty * per_unit
        else:
            raise ValidationError(f'Unknown allocation method "{method}".')
        out.append(w)
    if sum(out, ZERO) <= 0:
        raise ValidationError('The allocation basis adds up to zero.')
    return out


def _split(total, weights):
    """Proportional split in cents; the last row takes the remainder so the sum is exact."""
    wsum, running, out = sum(weights, ZERO), ZERO, []
    for i, w in enumerate(weights):
        amt = (total - running) if i == len(weights) - 1 else (total * w / wsum).quantize(Q2, ROUND_HALF_UP)
        running += amt
        out.append(amt)
    return out


# --------------------------------------------------------------------------- #
# Per costing method
# --------------------------------------------------------------------------- #
def _plan_fifo(items, layers):
    for pl in items:
        layer = (StockValuationLayer.objects.select_for_update().filter(stock_move=pl.move).first())
        if layer is None or layer.quantity <= 0:
            raise ValidationError(f'{pl.product.name}: the receipt has no FIFO layer. '
                                  'Run create_opening_fifo_layers or receive it again.')
        layers[pl.move.pk] = layer
        if layer.remaining_quantity <= 0:
            inv = ZERO
        elif layer.remaining_quantity >= layer.quantity:
            inv = pl.amount
        else:
            inv = (pl.amount * layer.remaining_quantity / layer.quantity).quantize(Q2, ROUND_HALF_UP)
        if layer.remaining_value + inv < 0:
            raise ValidationError(f'{pl.product.name}: a negative landed cost exceeds the value left '
                                  'in the receipt layer.')
        pl.inventory, pl.expensed = inv, pl.amount - inv


def _plan_average(product, items):
    on_hand = max(Decimal(str(product.available_stock())), ZERO)
    old = product.product_cost or ZERO
    left = on_hand
    for pl in sorted(items, key=lambda p: p.move.pk, reverse=True):      # newest receipt first
        qty = _qty(pl.move)
        covered = min(left, qty)
        left -= covered
        inv = pl.amount if covered >= qty else (pl.amount * covered / qty).quantize(Q2, ROUND_HALF_UP)
        pl.inventory, pl.expensed = inv, pl.amount - inv
    inv_total = sum((pl.inventory for pl in items), ZERO)
    new = old
    if on_hand > 0 and inv_total != 0:
        new = ((on_hand * old + inv_total) / on_hand).quantize(Q4, ROUND_HALF_UP)
    if new < 0:
        raise ValidationError(f'{product.name}: the landed cost would make its cost negative.')
    return old, new, on_hand, inv_total


def _apply_fifo(product, pl, layer, lc, account_move):
    if not pl.inventory:
        return
    layer.remaining_value += pl.inventory
    layer.save(update_fields=['remaining_value'])
    # Audit row. stock_move stays None: the receipt move already owns its layer (one per move).
    StockValuationLayer.objects.create(
        product=product, company_id=product.company_id, lot_id=pl.move.lot_id,
        quantity=ZERO, remaining_quantity=ZERO, remaining_value=ZERO,
        unit_cost=ZERO, value=pl.inventory, source_type='REVALUATION',
        reference=lc.name[:64], description=f'Landed cost on move {pl.move.pk}',
        account_move=account_move)


def _apply_average(product, items, plan, lc, account_move, user):
    old, new, on_hand, inv_total = plan
    if new == old:
        return
    ProductCosting.objects.create(
        product=product, company_id=product.company_id, source=ProductCosting.Source.LANDED_COST,
        costing_method=product.costing_method, landed_cost=lc, old_cost=old, new_cost=new,
        qty_before=on_hand.quantize(Q2, ROUND_HALF_UP), revaluation_amount=inv_total,
        reason=f'Landed cost {lc.name}', created_by=user, account_move=account_move)
    product.product_cost = new
    product.save(update_fields=['product_cost', 'updated_at'])


def _book(book, accounts, account, signed):
    book[account.pk] += signed
    accounts[account.pk] = account