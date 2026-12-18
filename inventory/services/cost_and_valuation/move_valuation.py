"""inventory/services/valuation/move_valuation.py

Values the completed moves of a picking, one move at a time, BEFORE any journal entry is posted.

For every move that crosses the company boundary it decides the unit cost the stock moved at,
stores it in StockMove.unit_cost, and (AVCO only) moves Product.product_cost with a ProductCosting
row. The accounting functions then read StockMove.unit_cost; they never read product_cost.

Cost rules (storage UoM, company currency):

                      standard ('manual')           average
  receipt             current standard              PO line cost  -> weighted average moves
                      (variance vs PO is returned)
  customer return     current standard              original move's unit_cost (fallback: average)
                                                    -> weighted average moves
  delivery            current standard              current average
  supplier return     current standard              current average
  adjustment          current standard              current average

Standard receipts never change cost; their variance (PO cost - standard) * qty goes to accounting.
FIFO products go through fifo_valuation: incoming moves open a layer (receipt: PO cost; customer
return: the original move's unit_cost; adjustment: product_cost), outgoing moves consume the oldest
layers, and StockMove.unit_cost is the layer's cost.

Locks: the product row is locked here (products in pk order, so two pickings cannot deadlock).
complete() has already locked quants by location pk, so this runs quants -> product. Anything else
that takes a product lock must therefore not lock quant rows afterwards.
"""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction

from inventory.models import Product, ProductCosting, StockMove
from inventory.services.cost_and_valuation import fifo_valuation as fifo
from inventory.services.cost_and_valuation.valuation_and_costing_service import (   # adjust to your module path
    classify_move, get_receipt_unit_cost,
)

ZERO = Decimal('0')
Q2 = Decimal('0.01')
Q4 = Decimal('0.0001')

STANDARD = 'manual'      # Product.COSTING_METHODS: 'manual' is the standard price
AVERAGE = 'average'
FIFO = 'fifo'


@dataclass(frozen=True)
class MoveValuation:
    move: StockMove
    kind: str                    # receipt | customer_return | delivery | supplier_return | adjustment
    unit_cost: Decimal           # what StockMove.unit_cost now holds
    value: Decimal               # qty * unit_cost, always positive
    variance: Decimal = ZERO     # standard receipts only: (PO cost - standard) * qty


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
@transaction.atomic
def value_completed_moves(picking, user=None):
    """Value every completed, not-yet-valued move of `picking`. Idempotent: a move that already has a
    unit_cost is skipped. Returns [MoveValuation] ordered by move id (empty if nothing was valued)."""
    moves = list(
        StockMove.objects
        .filter(picking=picking, status=StockMove.Status.COMPLETED, unit_cost__isnull=True)
        .select_related('product', 'product__company', 'source_location', 'dest_location', 'picking',
                        'purchase_line', 'purchase_line__purchase_order', 'origin_returned_move')
        .order_by('id'))

    by_product = defaultdict(list)
    for move in moves:
        kind, sign = classify_move(move)
        if kind:
            by_product[move.product_id].append((move, kind, sign))

    results = []
    for product_id in sorted(by_product):
        product = Product.objects.select_for_update().get(pk=product_id)
        results.extend(_value_product_moves(product, by_product[product_id], user))
    results.sort(key=lambda r: r.move.pk)
    return results


# --------------------------------------------------------------------------- #
# One product
# --------------------------------------------------------------------------- #
def _value_product_moves(product, items, user):
    method = product.costing_method
    if method not in (AVERAGE, STANDARD, FIFO):
        raise ValidationError(f'{product.name} has an unknown costing method "{method}".')
    if method == FIFO:
        return [_value_fifo_move(product, move, kind, sign) for move, kind, sign in items]

    # Quants already include every move of this picking, so rebuild the quantity BEFORE the first
    # of them and walk forward. This is the AVCO qty_before that must exclude what just arrived.
    net = sum((sign * _qty(move) for move, _kind, sign in items), ZERO)
    running = Decimal(str(product.available_stock())) - net

    out = []
    for move, kind, sign in items:
        qty = _qty(move)
        unit_cost, variance = _unit_cost(product, move, kind, method, qty)

        if method == AVERAGE and kind in ('receipt', 'customer_return'):
            old_cost = product.product_cost or ZERO
            new_cost = _average_after_incoming(old_cost, running, qty, unit_cost)
            if new_cost != old_cost:
                _record_average_change(product, move, old_cost, new_cost, running, qty, unit_cost, user)

        # update(), not save(): StockMove.save() would recompute the picking mid-validation.
        StockMove.objects.filter(pk=move.pk).update(unit_cost=unit_cost)
        move.unit_cost = unit_cost
        running += sign * qty

        out.append(MoveValuation(move=move, kind=kind, unit_cost=unit_cost,
                                 value=(qty * unit_cost).quantize(Q2, rounding=ROUND_HALF_UP),
                                 variance=variance))
    return out


_SOURCE_TYPE = {
    'receipt': 'RECEIPT', 'customer_return': 'CUSTOMER_RETURN', 'delivery': 'DELIVERY',
    'supplier_return': 'SUPPLIER_RETURN', 'adjustment': 'ADJUSTMENT',
}


def _value_fifo_move(product, move, kind, sign):
    qty = _qty(move)
    source_type = _SOURCE_TYPE[kind]
    if sign > 0:
        layer = fifo.receive(product, move, qty, _fifo_incoming_cost(product, move, kind), source_type)
    else:
        layer = fifo.consume(product, move, qty, source_type)
    StockMove.objects.filter(pk=move.pk).update(unit_cost=layer.unit_cost)
    move.unit_cost = layer.unit_cost
    return MoveValuation(move=move, kind=kind, unit_cost=layer.unit_cost, value=abs(layer.value))


def _fifo_incoming_cost(product, move, kind):
    if kind == 'receipt':
        cost = get_receipt_unit_cost(move)
    elif kind == 'customer_return':
        origin = move.origin_returned_move
        cost = origin.unit_cost if origin is not None and origin.unit_cost is not None else product.product_cost
    else:
        cost = product.product_cost
    return _need_cost(cost, product)


def _qty(move):
    """Storage-UoM quantity exactly as complete() wrote it to the quants."""
    return move._round_storage(Decimal(str(move.quantity_in_storage_uom)))


def _need_cost(cost, product):
    if cost is None:
        raise ValidationError(f'{product.name} has no cost; set a cost before moving it.')
    return Decimal(str(cost)).quantize(Q4, rounding=ROUND_HALF_UP)


def _unit_cost(product, move, kind, method, qty):
    """(unit_cost, variance) for one move."""
    current = product.product_cost

    if method == STANDARD:
        cost = _need_cost(current, product)
        variance = ZERO
        if kind == 'receipt':
            paid = get_receipt_unit_cost(move)
            if paid is not None:
                variance = ((Decimal(str(paid)) - cost) * qty).quantize(Q2, rounding=ROUND_HALF_UP)
        return cost, variance

    # average
    if kind == 'receipt':
        cost = get_receipt_unit_cost(move)
    elif kind == 'customer_return':
        origin = move.origin_returned_move
        cost = origin.unit_cost if origin is not None and origin.unit_cost is not None else current
    else:
        cost = current
    return _need_cost(cost, product), ZERO


def _average_after_incoming(old_cost, qty_before, qty_in, unit_cost):
    """Weighted average after `qty_in` arrives at `unit_cost`. With no positive stock there is
    nothing to average with, so the incoming cost becomes the cost."""
    if qty_before <= 0:
        return unit_cost
    total = qty_before + qty_in
    return ((qty_before * old_cost + qty_in * unit_cost) / total).quantize(Q4, rounding=ROUND_HALF_UP)


def _fit(field_name, value):
    """`value` rounded to the decimal_places of ProductCosting.<field_name>.

    ProductCosting.save() runs full_clean(), whose DecimalValidator counts trailing zeros, so a
    Decimal such as 10.00000000 (a UoM rounding step multiplied in) or 0.000000 (a running
    quantity) is rejected by a 2- or 6-decimal field even though its value is fine."""
    places = ProductCosting._meta.get_field(field_name).decimal_places
    return Decimal(value).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _record_average_change(product, move, old_cost, new_cost, qty_before, qty_in, unit_cost, user):
    ProductCosting.objects.create(
        product=product, company_id=product.company_id, source=ProductCosting.Source.RECEIPT,
        costing_method=product.costing_method, stock_move=move,
        old_cost=_fit('old_cost', old_cost), new_cost=_fit('new_cost', new_cost),
        qty_before=_fit('qty_before', qty_before), incoming_qty=_fit('incoming_qty', qty_in),
        incoming_unit_cost=_fit('incoming_unit_cost', unit_cost), created_by=user)
    product.product_cost = new_cost
    product.save(update_fields=['product_cost', 'updated_at'])
