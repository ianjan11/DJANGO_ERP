"""inventory/services/valuation/costing_method.py

Switching a product's costing method. Product._check_costing_method_change blocks a plain edit
once a product holds stock, because the cost has to be converted:

    average / standard -> FIFO : one opening layer for the on-hand quantity at product_cost
    FIFO -> average / standard : product_cost = sum(remaining_value) / qty_on_hand, and the open
                                 layers are emptied so a later switch back cannot count them twice
    average <-> standard       : nothing to convert, product_cost stays

Total stock value is unchanged by every one of these, so no accounting entry is posted.
Lock order: product row -> layers -> quants (available_stock reads quants last).
"""
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction

from inventory.models import Product, ProductCosting, StockValuationLayer

FIFO = 'fifo'


@transaction.atomic
def change_costing_method(product_id, new_method, user=None):
    product = Product.objects.select_for_update().get(pk=product_id)
    old_method = product.costing_method

    if new_method not in dict(Product.COSTING_METHODS):
        raise ValidationError(f'Unknown costing method "{new_method}".')
    if new_method == old_method:
        return product
    if product.has_open_moves():
        raise ValidationError(f'{product.name} has open stock moves; finish or cancel them before '
                              'changing its costing method.')
    qty = product.available_stock()
    if qty < 0:
        raise ValidationError(f'{product.name} has negative stock ({qty}); correct it before '
                              'changing its costing method.')

    # The flag lets Product._check_costing_method_change through; set before the first save.
    product._costing_switch_via_service = True
    product.costing_method = new_method
    update_fields = ['costing_method', 'updated_at']

    if new_method == FIFO:
        _open_fifo(product, qty, old_method)
    elif old_method == FIFO:
        if _close_fifo(product, qty, new_method, user):
            update_fields.append('product_cost')

    product.save(update_fields=update_fields)
    return product


def _open_fifo(product, qty, old_method):
    """One opening layer for what is on hand, at the current cost."""
    if qty <= 0:
        return
    if product.product_cost is None:
        raise ValidationError(f'{product.name} has stock but no cost; set a cost before switching to FIFO.')
    # Layer.clean() requires product.costing_method == 'fifo': already set in memory by the caller.
    StockValuationLayer.objects.create(
        product=product, company_id=product.company_id,
        quantity=qty, remaining_quantity=qty, unit_cost=product.product_cost,
        source_type='ADJUSTMENT', reference='Opening layer',
        description=f'Costing method changed from {old_method} to fifo')


def _close_fifo(product, qty, new_method, user):
    """Collapse the open layers into one average cost. Returns True if product_cost was changed."""
    layers = list(StockValuationLayer.objects.select_for_update()
                  .filter(product=product, company_id=product.company_id, remaining_quantity__gt=0)
                  .order_by('created_at', 'id'))
    layer_qty = sum((l.remaining_quantity for l in layers), Decimal('0'))
    layer_value = sum((l.remaining_value for l in layers), Decimal('0'))
    if layer_qty != qty:
        raise ValidationError(f'FIFO layers hold {layer_qty} of {product.name} but stock on hand is {qty}; '
                              'reconcile them before changing the costing method.')

    for layer in layers:
        layer.remaining_quantity = Decimal('0')
        layer.remaining_value = Decimal('0')
        layer.save(update_fields=['remaining_quantity', 'remaining_value'])

    if qty <= 0:
        return False                      # no stock: keep whatever product_cost says

    new_cost = (layer_value / qty).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)
    old_cost = product.product_cost or Decimal('0')
    if new_cost != old_cost:
        ProductCosting.objects.create(
            product=product, company_id=product.company_id, source=ProductCosting.Source.MANUAL,
            costing_method=new_method, old_cost=old_cost, new_cost=new_cost, qty_before=qty,
            revaluation_amount=Decimal('0'),
            reason=f'Costing method changed from fifo to {new_method}', created_by=user)
    product.product_cost = new_cost
    return True