"""inventory/services/valuation/fifo_valuation.py

FIFO layers: receive() opens a layer, consume() draws the oldest layers down. Called per move by
move_valuation.py, inside the picking-validation transaction, with the product row already locked.

  receive : one incoming layer, remaining_quantity = quantity.
  consume : walks open layers oldest first (a supplier return takes the layer it returns first),
            reduces their remaining_quantity / remaining_value, then writes ONE outgoing layer
            (negative quantity and value, remaining 0) whose value is what accounting posts.

A shortage is refused: consuming more than the layers hold raises, which rolls the validation back.

Lock order: product row (caller) -> layers (here) -> quants (already written by complete()).
"""
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError

from inventory.models import StockValuationLayer

ZERO = Decimal('0')
Q2 = Decimal('0.01')
Q4 = Decimal('0.0001')


def open_layers(product, lock=True):
    """Layers with stock left, oldest first."""
    qs = (StockValuationLayer.objects
          .filter(product=product, company_id=product.company_id, remaining_quantity__gt=0)
          .order_by('created_at', 'id'))
    return qs.select_for_update() if lock else qs


def on_hand(product):
    """(quantity, value) still held in open layers."""
    layers = list(open_layers(product, lock=False))
    return (sum((l.remaining_quantity for l in layers), ZERO),
            sum((l.remaining_value for l in layers), ZERO))


def _reference(move):
    return (move.picking.name if move.picking_id else '')[:64]


def receive(product, move, qty, unit_cost, source_type):
    qty = qty.quantize(Q2, rounding=ROUND_HALF_UP)
    layer = StockValuationLayer.objects.create(
        product=product, company_id=product.company_id, lot_id=move.lot_id, stock_move=move,
        quantity=qty, unit_cost=unit_cost, source_type=source_type, reference=_reference(move))
    sync_product_cost(product)
    return layer


def consume(product, move, qty, source_type):
    qty = qty.quantize(Q2, rounding=ROUND_HALF_UP)
    layers = list(open_layers(product))
    # A supplier return gives back the goods of one receipt: take that layer first.
    if source_type == 'SUPPLIER_RETURN' and move.origin_returned_move_id:
        origin = next((l for l in layers if l.stock_move_id == move.origin_returned_move_id), None)
        if origin is not None:
            layers.remove(origin)
            layers.insert(0, origin)

    available = sum((l.remaining_quantity for l in layers), ZERO)
    if available < qty:
        raise ValidationError(
            f'{product.name}: FIFO layers hold {available} but {qty} is needed. '
            'Receive the stock first, or run create_opening_fifo_layers for products that predate layers.')

    need, consumed = qty, ZERO
    for layer in layers:
        if need <= 0:
            break
        take = min(layer.remaining_quantity, need)
        if take == layer.remaining_quantity:
            cost = layer.remaining_value          # the last of a layer takes its whole value: no dust
        else:
            # share of the layer's remaining VALUE, not take * unit_cost: after a revaluation they differ
            cost = (layer.remaining_value * take / layer.remaining_quantity).quantize(Q2, rounding=ROUND_HALF_UP)
            cost = min(cost, layer.remaining_value)
        layer.remaining_quantity -= take
        layer.remaining_value -= cost
        layer.save(update_fields=['remaining_quantity', 'remaining_value'])
        consumed += cost
        need -= take

    out = StockValuationLayer.objects.create(
        product=product, company_id=product.company_id, lot_id=move.lot_id, stock_move=move,
        quantity=-qty, remaining_quantity=ZERO, remaining_value=ZERO,
        unit_cost=(consumed / qty).quantize(Q4, rounding=ROUND_HALF_UP), value=-consumed,
        source_type=source_type, reference=_reference(move))
    sync_product_cost(product)
    return out



def sync_product_cost(product):
    first = open_layers(product, lock=False).first()
    if first is None:
        return
    cost = (first.remaining_value / first.remaining_quantity).quantize(Q4, rounding=ROUND_HALF_UP)
    if cost != product.product_cost:
        product.product_cost = cost
        product.save(update_fields=['product_cost', 'updated_at'])