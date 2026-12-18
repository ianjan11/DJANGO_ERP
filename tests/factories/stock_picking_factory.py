from inventory.models import StockLocation, StockPicking
from tests.factories.stock_helpers import get_bin, get_warehouse
from tests.factories.stock_move_factory import STATES, StockMoveFactory

# kind -> Warehouse field holding that picking type (see Warehouse.PICKING_TYPE_FIELDS)
KIND_TO_TYPE = {
    "receipt": "in_type",
    "delivery": "out_type",
    "internal": "int_type",
    "customer_return": "cust_return_type",
    "supplier_return": "sup_return_type",
    # multi-step only: archived on a warehouse whose steps don't need them
    "qc": "qc_type",
    "storage": "store_type",
    "pick": "pick_type",
    "pack": "pack_type",
}


class StockPickingFactory:
    """
    Create a StockPicking from a warehouse's own picking type, so source/dest
    locations, warehouse, company and the sequence name ("WH1/IN/00001") are
    filled in by the model exactly as in production.

        picking = StockPickingFactory.create(
            company=self.company,
            kind="receipt",
            moves=[(product, 10), (other_product, 5)],
            state="assigned",
        )

    `moves` items are (product, quantity) tuples or dicts of StockMoveFactory kwargs.

    `state`:
        draft      -> picking + draft moves
        confirmed  -> picking.action_confirm()
        assigned   -> picking.action_assign()  (reserves; needs stock in source)
        done       -> assign, then picking.validate(user=user)
                      (also runs cost valuation / accounting for the picking)

    Picking-type rules (from Warehouse._picking_type_specs):
      * Types the warehouse's steps don't need (pick/pack/qc/storage on a
        1-step warehouse) are archived, and asking for one raises ValueError.
      * "internal" defaults to Stock -> Stock, which a move cannot use, so the
        destination becomes a bin under Stock unless dest_location is given.
    """

    @classmethod
    def resolve_picking_type(cls, warehouse, kind):
        if kind not in KIND_TO_TYPE:
            raise ValueError(f"kind must be one of {tuple(KIND_TO_TYPE)}, got {kind!r}")

        # Same repair the model does on save(): a type with no default location is unusable.
        if warehouse._picking_types_need_repair():
            warehouse._sync_picking_types()
            warehouse._sync_routes()

        picking_type = getattr(warehouse, KIND_TO_TYPE[kind])
        if not picking_type.active:
            raise ValueError(
                f'The "{kind}" picking type is archived on warehouse {warehouse.code} '
                f'(reception_steps={warehouse.reception_steps}, '
                f'delivery_steps={warehouse.delivery_steps}). '
                'Create the warehouse with the steps that need it.')
        return picking_type

    @classmethod
    def create(
        cls,
        company=None,
        warehouse=None,
        kind="receipt",
        picking_type=None,
        moves=None,
        state="draft",
        user=None,
        **overrides,
    ):
        if state not in STATES:
            raise ValueError(f"state must be one of {STATES}, got {state!r}")

        if picking_type is None:
            warehouse = warehouse or get_warehouse(company)
            picking_type = cls.resolve_picking_type(warehouse, kind)
        else:
            warehouse = picking_type.warehouse

        data = {"picking_type": picking_type}
        data.update(overrides)

        source = data.get("source_location") or picking_type.default_source_location
        dest = data.get("dest_location") or picking_type.default_dest_location
        if source is not None and source == dest and "dest_location" not in data:
            if source.usage != StockLocation.Usage.INTERNAL:
                raise ValueError("Source and destination are the same non-internal location.")
            data["dest_location"] = get_bin(warehouse)

        picking = StockPicking.objects.create(**data)

        for item in moves or []:
            if isinstance(item, dict):
                StockMoveFactory.create(picking=picking, **item)
            else:
                product, quantity = item
                StockMoveFactory.create(picking=picking, product=product, quantity=quantity)

        return cls._advance(picking, state, user)

    @classmethod
    def _advance(cls, picking, state, user):
        if state == "confirmed":
            picking.action_confirm()
        elif state in ("assigned", "done"):
            picking.action_assign()
            if state == "done":
                picking.validate(user=user)

        picking.refresh_from_db()
        return picking

    # -- shortcuts ---------------------------------------------------------- #
    @classmethod
    def receipt(cls, company=None, **kwargs):
        return cls.create(company=company, kind="receipt", **kwargs)

    @classmethod
    def delivery(cls, company=None, **kwargs):
        return cls.create(company=company, kind="delivery", **kwargs)

    @classmethod
    def internal(cls, company=None, **kwargs):
        return cls.create(company=company, kind="internal", **kwargs)