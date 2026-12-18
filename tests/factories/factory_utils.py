from decimal import Decimal

from inventory.models import StockLocation


def to_decimal(value):
    return value if isinstance(value, Decimal) else Decimal(str(value))


def has_field(model, name):
    try:
        model._meta.get_field(name)
        return True
    except Exception:
        return False


def parse_line(item):
    """(product, qty) | (product, qty, price) | dict  ->  dict with product/quantity[/price_unit]."""
    if isinstance(item, dict):
        return dict(item)
    product, quantity, *rest = item
    data = {"product": product, "quantity": quantity}
    if rest:
        data["price_unit"] = rest[0]
    return data


def get_bin(warehouse, name="Test Bin"):
    """Internal sub-location under Stock (the Internal Transfers type is Stock -> Stock,
    and a move cannot have source == destination)."""
    location, _ = StockLocation.objects.get_or_create(
        name=name,
        parent=warehouse.lot_stock,
        defaults={"usage": StockLocation.Usage.INTERNAL, "company": warehouse.company},
    )
    return location
