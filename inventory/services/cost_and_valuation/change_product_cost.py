"""inventory/services/valuation/change_product_cost.py

The manual entry point: a user sets a new cost (or the opening cost of a new product).

  average / standard : new cost applies to what is on hand. The effect on stock is
                       (new_cost - old_cost) * max(qty_on_hand, 0). It is posted (gain or loss) when the
                       product's valuation is 'automated' and the amount is not zero, and logged in an
                       append-only ProductCosting row (source MANUAL) that carries the journal entry.
  FIFO               : value lives in the layers, so a single cost number cannot revalue stock. Allowed
                       only for a FIFO product with no stock and no open layers (an opening cost used as
                       the fallback before the first receipt); refused otherwise.

Receipts do NOT come through here: they are valued per move by move_valuation.py.

Lock order: product row -> layers -> quants (available_stock reads quants last).
"""
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction

from inventory.models import Product, ProductCosting, StockValuationLayer
# adjust to wherever your revaluation posting service lives
from inventory.services.cost_and_valuation.inventory_revaluation_service import inventory_revaluation_service

ZERO = Decimal('0')
Q2 = Decimal('0.01')
Q4 = Decimal('0.0001')
FIFO = 'fifo'


@transaction.atomic
def change_product_cost(product_id, new_cost, reason, user=None):
    """Returns the ProductCosting row (None for a FIFO opening cost, which has no history row)."""
    product = Product.objects.select_for_update().get(pk=product_id)

    try:
        new_cost = Decimal(str(new_cost)).quantize(Q4, rounding=ROUND_HALF_UP)
    except Exception:
        raise ValidationError('The new cost is not a valid number.')
    if new_cost < 0:
        raise ValidationError('Cost cannot be negative.')

    if new_cost >= product.default_price:
        raise ValidationError(
            "Cost price must be lower than the default selling price."
        )

    reason = (reason or '').strip()
    if not reason:
        raise ValidationError('A reason is required for a cost change.')
    if not product.is_stockable:
        raise ValidationError(f'{product.name} is a {product.get_product_type_display()}; it carries no cost.')

    old_cost = product.product_cost
    if old_cost is not None and new_cost == old_cost:
        raise ValidationError('The new cost equals the current cost.')

    qty = Decimal(str(product.available_stock()))

    if product.costing_method == FIFO:
        return _set_fifo_opening_cost(product, new_cost, qty)

    base = old_cost if old_cost is not None else ZERO
    on_hand = max(qty, ZERO)
    previous_value = (base * on_hand).quantize(Q2, rounding=ROUND_HALF_UP)
    revaluation = ((new_cost - base) * on_hand).quantize(Q2, rounding=ROUND_HALF_UP)

    # Post first: ProductCosting is append-only, so the row is created already holding its entry.
    account_move = None
    if revaluation != 0 and product.posts_accounting:
        account_move = inventory_revaluation_service(
            product, user, previous_value, previous_value + revaluation, company=product.company)

    costing = ProductCosting.objects.create(
        product=product, company_id=product.company_id, source=ProductCosting.Source.MANUAL,
        costing_method=product.costing_method, old_cost=base, new_cost=new_cost, qty_before=qty,
        revaluation_amount=revaluation, reason=reason, created_by=user, account_move=account_move)

    product.product_cost = new_cost
    product.save(update_fields=['product_cost', 'updated_at'])
    return costing


def _set_fifo_opening_cost(product, new_cost, qty):
    has_layers = StockValuationLayer.objects.filter(
        product=product, company_id=product.company_id, remaining_quantity__gt=0).exists()
    if qty != 0 or has_layers:
        raise ValidationError(
            f'{product.name} is costed by FIFO: its cost comes from its layers and cannot be set by hand '
            'while it holds stock.')
    product.product_cost = new_cost
    product.save(update_fields=['product_cost', 'updated_at'])
    return None