from inventory.models import StockMove
from tests.factories.product_factory import ProductFactory
from tests.factories.stock_helpers import to_decimal

# Ordered lifecycle a factory can drive a move through.
STATES = ("draft", "confirmed", "assigned", "done")


class StockMoveFactory:
    """
    Create a StockMove, optionally pushed through its state machine:

        draft      -> as created (no reservation)
        confirmed  -> move.confirm()
        assigned   -> + move.assign()    (reserves stock; needs quants in the source)
        done       -> + move.complete()  (moves quants)

    Locations default to the picking's, so `picking=` is usually all you need.
    Note: 'done' here completes the MOVE only. It does NOT run valuation;
    use StockPickingFactory(state="done") / picking.validate() for that.
    """

    @classmethod
    def create(
        cls,
        picking=None,
        product=None,
        quantity=1,
        source_location=None,
        dest_location=None,
        state="draft",
        company=None,
        **overrides,
    ):
        if state not in STATES:
            raise ValueError(f"state must be one of {STATES}, got {state!r}")

        if company is None and picking is not None:
            company = picking.company
        if product is None:
            if company is None:
                raise ValueError("Pass a product, a picking or a company.")
            product = ProductFactory.create(company=company)

        if picking is not None:
            source_location = source_location or picking.source_location
            dest_location = dest_location or picking.dest_location
        if source_location is None or dest_location is None:
            raise ValueError(
                "source_location and dest_location are required when no picking is given.")

        data = {
            "product": product,
            "picking": picking,
            "quantity": to_decimal(quantity),
            "source_location": source_location,
            "dest_location": dest_location,
        }
        data.update(overrides)
        # status is always DRAFT on creation; use `state=` to advance it.
        move = StockMove.objects.create(**data)

        return cls._advance(move, state)

    @classmethod
    def _advance(cls, move, state):
        if state == "draft":
            return move

        move.confirm()
        if state == "confirmed":
            return move

        move.assign()
        if state == "assigned":
            return move

        move.complete()
        move.refresh_from_db()
        return move