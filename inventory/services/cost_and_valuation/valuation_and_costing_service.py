"""inventory/services/cost_and_valuation/valuation_and_costing_service.py

What the ACCOUNTING side asks the valuation side: "what did this stock move at?"

Cost is never derived here. move_valuation.py records it when a picking is validated
(StockMove.unit_cost, plus the FIFO layer where one exists); this module only READS it, so the journal
entry and the stock valuation can never disagree. A move that has not been valued raises: there is no
silent fallback to Product.product_cost.

Four directions, one entry point, get_cost(direction, ...):

    INCOMING  a stock move that brings stock in   (vendor receipt, customer return)   -> move
    OUTGOING  a stock move that sends stock out   (delivery, supplier return)         -> move
    SALES     a customer invoice line (outgoing invoice): cost of what was delivered  -> sale line
    PURCHASE  a vendor bill line (incoming invoice): cost recorded at receipt         -> purchase line

Every call returns a Cost (picking-level: a list of them). All amounts are company currency,
quantities are storage UoM, value and variance are rounded to 2 places.

    value            what the STOCK moved at. Post this to the inventory valuation account.
    document_value   what the DOCUMENT says (PO cost * qty), or None when there is no purchase line.
                     Post this to GRNI. It always equals value + variance, so entries balance.
    variance         document_value - value. Non-zero for standard-cost receipts (PO cost differs from
                     the standard) and for supplier returns of such receipts: price-difference account.
"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from django.core.exceptions import ValidationError
from django.utils import timezone

from core.services.currency_exchange_service import _get_rate
from inventory.models import StockMove, StockLocation

ZERO = Decimal('0')
Q2 = Decimal('0.01')
Q4 = Decimal('0.0001')

STANDARD = 'manual'


class Direction:
    INCOMING = 'incoming'
    OUTGOING = 'outgoing'
    SALES = 'sales'
    PURCHASE = 'purchase'


@dataclass(frozen=True)
class Cost:
    direction: str
    kind: str                       # receipt | customer_return | delivery | supplier_return | adjustment
                                    # | sale_line | purchase_line
    quantity: Decimal               # storage UoM
    unit_cost: Decimal              # what the stock moved at, per storage unit
    value: Decimal                  # what the stock moved at, in total
    document_unit_cost: Optional[Decimal] = None
    variance: Decimal = ZERO
    estimated: bool = False         # True: no valued move existed and the current cost / PO cost was used
    move: Optional[object] = None   # the StockMove, for move-level costs

    @property
    def document_value(self):
        return None if self.document_unit_cost is None else self.value + self.variance


# --------------------------------------------------------------------------- #
# Location boundary helpers (single source of truth for inflows / outflows)
# --------------------------------------------------------------------------- #
def _is_incoming_move(move):
    """Determine if a move brings stock IN based on physical location boundaries."""
    internal = StockLocation.Usage.INTERNAL
    src = getattr(move.source_location, 'usage', None)
    dst = getattr(move.dest_location, 'usage', None)
    if not src or not dst:
        picking = getattr(move, 'picking', None)
        if picking:
            src = getattr(picking.source_location, 'usage', None)
            dst = getattr(picking.dest_location, 'usage', None)
    return dst == internal and src != internal


def _is_outgoing_move(move):
    """Determine if a move sends stock OUT based on physical location boundaries."""
    internal = StockLocation.Usage.INTERNAL
    src = getattr(move.source_location, 'usage', None)
    dst = getattr(move.dest_location, 'usage', None)
    if not src or not dst:
        picking = getattr(move, 'picking', None)
        if picking:
            src = getattr(picking.source_location, 'usage', None)
            dst = getattr(picking.dest_location, 'usage', None)
    return src == internal and dst != internal


def classify_move(move):
    """(kind, sign) with sign +1 for stock in, -1 for stock out; (None, 0) for moves that are not valued
    (internal transfers, transit, anything not listed). Used by move_valuation AND by the cost helpers
    below, so valuation and accounting always agree on what a move is.

    Returns are recognised by what the move references, as in StockPicking._return_kind:
      an incoming move tied to a sale line      -> customer return
      an outgoing move tied to a purchase line  -> supplier return"""
    move_type = move.move_type
    if move_type == 'ADJUSTMENT':
        return 'adjustment', (1 if _is_incoming_move(move) else -1)
    if _is_incoming_move(move) and move_type in ('RECEIPT', 'CUSTOMER RETURN'):
        return ('customer_return' if move.sale_line_id else 'receipt'), 1
    if _is_outgoing_move(move) and move_type in ('SALES', 'RETURN TO SUPPLIER'):
        return ('supplier_return' if move.purchase_line_id else 'delivery'), -1
    return None, 0


# --------------------------------------------------------------------------- #
# Purchase cost of a line (what a receipt is valued at; also the document cost)
# --------------------------------------------------------------------------- #
def _storage_qty(quantity, uom, product):
    """Convert a quantity expressed in `uom` into the product's storage UoM."""
    uom = uom or product.uom
    return Decimal(str(uom.convert_to(quantity, product.uom)))


def _non_recoverable_tax(tax_data):
    """
    Taxes the company cannot reclaim are a real cost of the goods
    (import duty, non-deductible VAT, excise) and must be capitalised.
    Recoverable taxes (normal input VAT) are NOT part of inventory cost.
    """
    total = ZERO
    for item in tax_data.get('lines') or []:
        tax = item['tax']
        if not tax.is_recoverable:
            total += item['amount']
    return total


def _purchase_line_unit_cost_document(purchase_line, product):
    """(unit_cost, currency): cost of ONE storage-UoM unit of a purchase line, in the PURCHASE-ORDER currency."""
    tax_data = purchase_line.compute_taxes(tax_use='PURCHASE')
    base = tax_data.get('base')
    if base is None:
        raise Exception(f'Purchase line {purchase_line.pk} has no tax-exclusive base.')

    ordered_qty = _storage_qty(
        Decimal(str(purchase_line.quantity)),
        getattr(purchase_line, 'product_uom', None),
        product,
    )
    if ordered_qty <= 0:
        raise Exception(f'Purchase line {purchase_line.pk} has an invalid quantity.')

    total_cost = Decimal(str(base)) + _non_recoverable_tax(tax_data)
    return total_cost / ordered_qty, purchase_line.purchase_order.currency


def get_receipt_unit_cost_document(stock_move):
    """
    Cost of ONE storage-UoM unit of a received move, in the PURCHASE-ORDER
    currency. Returns (unit_cost, currency); currency is None when the cost
    is already in company currency (fallback to product_cost).
    """
    product = stock_move.product
    purchase_line = getattr(stock_move, 'purchase_line', None)
    if purchase_line is None:
        return product.product_cost, None
    return _purchase_line_unit_cost_document(purchase_line, product)


def _to_company_currency(unit_cost, currency, company, when):
    if currency is None or currency == company.currency:
        return Decimal(unit_cost)
    rate = _get_rate(company=company, currency=currency, date=when)
    if not rate or Decimal(str(rate)) <= 0:
        raise Exception(f'No valid exchange rate for {currency} on {when}.')
    return Decimal(unit_cost) * Decimal(str(rate))


def get_receipt_unit_cost(stock_move):
    """Same as above but converted to COMPANY currency at the receipt date."""
    unit_cost, currency = get_receipt_unit_cost_document(stock_move)
    if unit_cost is None:
        return None
    picking = getattr(stock_move, 'picking', None)
    when = (picking.date_done if picking else None) or stock_move.created_at
    return _to_company_currency(unit_cost, currency, stock_move.product.company, when)


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _q2(x):
    return Decimal(str(x)).quantize(Q2, rounding=ROUND_HALF_UP)


def _q4(x):
    return Decimal(str(x)).quantize(Q4, rounding=ROUND_HALF_UP)


def _move_qty(move):
    """Storage-UoM quantity exactly as complete() wrote it to the quants."""
    return move._round_storage(Decimal(str(move.quantity_in_storage_uom)))


def _need_cost(cost, product):
    if cost is None:
        raise ValidationError(f'{product.name} has no cost; set a cost before valuing it.')
    return _q4(cost)


def _scale(net_value, net_document, net_qty, quantity):
    """(value, variance) for `quantity` out of a net of `net_qty`; exact when it is the whole net."""
    if quantity == net_qty:
        return net_value, net_document - net_value
    unit, doc_unit = net_value / net_qty, net_document / net_qty
    return _q2(unit * quantity), _q2((doc_unit - unit) * quantity)


# --------------------------------------------------------------------------- #
# INCOMING / OUTGOING: one stock move
# --------------------------------------------------------------------------- #
def get_move_cost(move, direction=None):
    """The recorded cost of one completed, valued move.

    `direction` (INCOMING or OUTGOING) is an assertion, not a hint: if the move goes the other way,
    or is a kind of move that is never valued, it raises. That catches wiring mistakes such as a
    customer return being posted through the delivery function."""
    kind, sign = classify_move(move)
    if kind is None:
        raise ValidationError(f'Move {move.pk} is not a valued move (internal transfer or transit).')
    if direction == Direction.INCOMING and sign < 0:
        raise ValidationError(f'Move {move.pk} ({kind}) takes stock out; it cannot be costed as incoming.')
    if direction == Direction.OUTGOING and sign > 0:
        raise ValidationError(f'Move {move.pk} ({kind}) brings stock in; it cannot be costed as outgoing.')
    if direction not in (None, Direction.INCOMING, Direction.OUTGOING):
        raise ValueError(f'A stock move has direction incoming or outgoing, not "{direction}".')
    if move.status != StockMove.Status.COMPLETED:
        raise ValidationError(f'Move {move.pk} is not completed, so it has no cost yet.')
    if move.unit_cost is None:
        raise ValidationError(
            f'Move {move.pk} of {move.product.name} has not been valued. '
            'Value the picking (value_completed_moves) before posting its journal entry.')

    qty = _move_qty(move)
    unit = Decimal(str(move.unit_cost))

    # FIFO: the layer holds the exact value (it can differ by cents from qty * unit_cost).
    layers = list(move.valuation_layers.all())
    value = abs(sum((l.value for l in layers), ZERO)) if layers else _q2(qty * unit)

    document_unit, variance = None, ZERO
    if move.purchase_line_id and kind in ('receipt', 'supplier_return'):
        paid = get_receipt_unit_cost(move)
        if paid is not None:
            document_unit = _q4(paid)
            variance = _q2((document_unit - unit) * qty)

    return Cost(direction=Direction.INCOMING if sign > 0 else Direction.OUTGOING, kind=kind,
                quantity=qty, unit_cost=_q4(unit), value=value,
                document_unit_cost=document_unit, variance=variance, move=move)


def get_picking_cost(picking, direction=None):
    """One Cost per valued move of a completed picking, ordered by move id. Moves that are never
    valued (internal transfers) are skipped. Group them by product category for the journal lines."""
    moves = (StockMove.objects
             .filter(picking=picking, status=StockMove.Status.COMPLETED)
             .select_related('product', 'product__company', 'product__category', 'source_location',
                             'dest_location', 'picking', 'purchase_line', 'purchase_line__purchase_order',
                             'sale_line')
             .prefetch_related('valuation_layers', 'lines')
             .order_by('id'))
    return [get_move_cost(m, direction) for m in moves if classify_move(m)[0] is not None]


def assert_lines_match(cost):
    """The accounting functions validate the execution lines of every move they post. Cost is recorded
    per MOVE, so also require the lines to add up to the quantity the move was valued for: otherwise
    the journal entry and the stock valuation would silently cover different quantities."""
    move = cost.move
    lines = list(move.lines.all())
    if not lines:
        raise ValidationError(f'Completed stock move {move.pk} for \'{move.product.name}\' has no stock move lines.')
    total = ZERO
    for line in lines:
        if line.product_id != move.product_id:
            raise ValidationError(f'Stock move line {line.pk} has a different product from its stock move.')
        qty = Decimal(str(line.quantity_in_storage_uom))
        if qty <= 0:
            raise ValidationError(f'Stock move line {line.pk} has a non-positive quantity.')
        total += qty
    if move._round_storage(total) != cost.quantity:
        raise ValidationError(
            f'Stock move {move.pk} was valued for {cost.quantity} but its lines add up to {total}.')


def total_value(costs):
    return sum((c.value for c in costs), ZERO)


# --------------------------------------------------------------------------- #
# SALES / PURCHASE: one invoice line
# --------------------------------------------------------------------------- #
def _line_costs(**line_filter):
    moves = (StockMove.objects
             .filter(status=StockMove.Status.COMPLETED, **line_filter)
             .select_related('product', 'product__company', 'source_location', 'dest_location', 'picking',
                             'purchase_line', 'purchase_line__purchase_order')
             .prefetch_related('valuation_layers')
             .order_by('id'))
    return [get_move_cost(m) for m in moves if classify_move(m)[0] is not None]


def _total(costs, attr='value'):
    return sum((getattr(c, attr) for c in costs), ZERO)


def get_sale_line_cost(sale_line, quantity=None, *, allow_estimate=False):
    """Cost of goods sold for a customer invoice line: what was DELIVERED for the line, net of what
    came back, at the cost each move recorded. `quantity` (storage UoM) is how much this invoice
    covers; it defaults to the net delivered quantity.

    Nothing delivered yet (invoicing on order) raises, unless allow_estimate=True: then the product's
    current cost is used and the result is flagged estimated. `quantity` is then required."""
    costs = _line_costs(sale_line=sale_line)
    out = [c for c in costs if c.kind == 'delivery']
    back = [c for c in costs if c.kind == 'customer_return']
    out_qty, out_val = _total(out, 'quantity'), _total(out)

    if out_qty > 0:
        net_qty, net_val = out_qty - _total(back, 'quantity'), out_val - _total(back)
        if quantity is None:
            quantity = max(net_qty, ZERO)
        if net_qty > 0:
            unit = net_val / net_qty
            value = net_val if quantity == net_qty else _q2(unit * quantity)
        else:                                   # everything came back: price it at what it was sold at
            unit = out_val / out_qty
            value = _q2(unit * quantity)
        return Cost(Direction.SALES, 'sale_line', quantity, _q4(unit), value)

    if not allow_estimate:
        raise ValidationError(f'Nothing delivered and valued for sale line {sale_line.pk}; '
                              'post its cost when the goods are delivered, or pass allow_estimate=True.')
    if quantity is None:
        raise ValidationError('A quantity is required to estimate the cost of an undelivered sale line.')
    unit = _need_cost(sale_line.product.product_cost, sale_line.product)
    return Cost(Direction.SALES, 'sale_line', quantity, unit, _q2(unit * quantity), estimated=True)


def get_purchase_line_cost(purchase_line, quantity=None, *, allow_estimate=False, date=None):
    """Cost recorded for a vendor bill line: what was RECEIVED for the line, net of what went back to
    the supplier. unit_cost is what the stock was valued at; document_unit_cost is the PO cost, which
    is what GRNI holds and what the bill is matched against. Compare the billed price with
    document_unit_cost (not unit_cost) to find the price difference.

    Nothing received yet (billing on ordered quantities) raises, unless allow_estimate=True: then the
    PO cost (or the standard, for standard-cost products) is used, converted at `date`."""
    costs = _line_costs(purchase_line=purchase_line)
    got = [c for c in costs if c.kind == 'receipt']
    back = [c for c in costs if c.kind == 'supplier_return']
    got_qty, got_val = _total(got, 'quantity'), _total(got)

    def doc_value(c):
        return c.document_value if c.document_value is not None else c.value

    if got_qty > 0:
        got_doc = sum((doc_value(c) for c in got), ZERO)
        net_qty = got_qty - _total(back, 'quantity')
        net_val = got_val - _total(back)
        net_doc = got_doc - sum((doc_value(c) for c in back), ZERO)
        if quantity is None:
            quantity = max(net_qty, ZERO)
        if net_qty > 0:
            unit, doc_unit = net_val / net_qty, net_doc / net_qty
            value, variance = _scale(net_val, net_doc, net_qty, quantity)
        else:                                   # everything went back: use what was received
            unit, doc_unit = got_val / got_qty, got_doc / got_qty
            value, variance = _q2(unit * quantity), _q2((doc_unit - unit) * quantity)
        return Cost(Direction.PURCHASE, 'purchase_line', quantity, _q4(unit), value,
                    document_unit_cost=_q4(doc_unit), variance=variance)

    if not allow_estimate:
        raise ValidationError(f'Nothing received and valued for purchase line {purchase_line.pk}; '
                              'receive the goods first, or pass allow_estimate=True.')
    product = purchase_line.product
    doc_foreign, currency = _purchase_line_unit_cost_document(purchase_line, product)
    doc_unit = _q4(_to_company_currency(doc_foreign, currency, product.company, date or timezone.now()))
    if quantity is None:
        quantity = _storage_qty(Decimal(str(purchase_line.quantity)),
                                getattr(purchase_line, 'product_uom', None), product)
    unit = _need_cost(product.product_cost, product) if product.costing_method == STANDARD else doc_unit
    return Cost(Direction.PURCHASE, 'purchase_line', quantity, unit, _q2(unit * quantity),
                document_unit_cost=doc_unit, variance=_q2((doc_unit - unit) * quantity), estimated=True)


def get_return_unit_cost(sale_line):
    """Weighted recorded unit cost of the goods that CAME BACK for a sale line (customer-return moves),
    or None when no return has been valued. This is the cost the return put the stock back at, so a
    credit note can clear the returned cost at that figure instead of today's product_cost."""
    back = [c for c in _line_costs(sale_line=sale_line) if c.kind == 'customer_return']
    qty = _total(back, 'quantity')
    return _q4(_total(back) / qty) if qty > 0 else None


def get_estimated_unit_cost(product):
    """The product's cost TODAY, for goods that have not moved yet (an invoice posted ahead of
    delivery). It is an estimate, and raises if the product has no cost instead of booking zero."""
    return _need_cost(product.product_cost, product)


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def get_cost(direction, *, move=None, line=None, quantity=None, allow_estimate=False, date=None):
    """The one helper accounting calls.

        get_cost(Direction.INCOMING, move=move)        receipt / customer return -> Cost
        get_cost(Direction.OUTGOING, move=move)        delivery / supplier return -> Cost
        get_cost(Direction.SALES,    line=sale_line)   customer invoice line     -> Cost
        get_cost(Direction.PURCHASE, line=purchase_line)  vendor bill line       -> Cost

    For a whole picking use get_picking_cost(picking, direction)."""
    if direction in (Direction.INCOMING, Direction.OUTGOING):
        if move is None:
            raise TypeError(f'direction "{direction}" needs move=...')
        return get_move_cost(move, direction)
    if direction == Direction.SALES:
        if line is None:
            raise TypeError('direction "sales" needs line=<sale line>')
        return get_sale_line_cost(line, quantity, allow_estimate=allow_estimate)
    if direction == Direction.PURCHASE:
        if line is None:
            raise TypeError('direction "purchase" needs line=<purchase line>')
        return get_purchase_line_cost(line, quantity, allow_estimate=allow_estimate, date=date)
    raise ValueError(f'Unknown cost direction "{direction}".')