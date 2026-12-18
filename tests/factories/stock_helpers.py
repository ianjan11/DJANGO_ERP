from decimal import Decimal

from inventory.models import StockLocation, Warehouse
from tests.factories.warehouse_factory import WarehouseFactory


def to_decimal(value):
    """Safe Decimal conversion (avoids float noise like 0.1 -> 0.1000000000000000055)."""
    return value if isinstance(value, Decimal) else Decimal(str(value))


def get_warehouse(company, **overrides):
    """Return the company's first active warehouse, creating one if none exists.

    Creating a Warehouse auto-creates its locations (Stock, Input, Output...),
    picking types and routes, so this is all a test needs for a working setup.
    """
    if company is None:
        raise ValueError("A company (or a warehouse) is required.")
    warehouse = Warehouse.objects.filter(company=company, active=True).first()
    return warehouse or WarehouseFactory.create(company=company, **overrides)


def get_bin(warehouse, name="Test Bin"):
    """An internal sub-location under the warehouse's Stock location.

    The warehouse's Internal Transfers type is Stock -> Stock, and a move with
    source == destination violates the `stock_move_src_ne_dest` constraint, so
    internal transfers in tests need a second internal location.
    """
    location, _ = StockLocation.objects.get_or_create(
        name=name,
        parent=warehouse.lot_stock,
        defaults={"usage": StockLocation.Usage.INTERNAL, "company": warehouse.company},
    )
    return location