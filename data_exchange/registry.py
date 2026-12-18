from django.urls.base import reverse

from data_exchange.importers.product import ProductImporter
from data_exchange.resources.inventory.product import ProductResource
from inventory.models import Product

RESOURCE_REGISTRY = {
    "products": {
        "label": "Products",
        "resource": ProductResource,
        "importer": ProductImporter,
        "model": Product,
        "permission": "inventory.view_product",
        "select_related": ("category", "uom"),
        "ordering": ("sku", "name"),
        "import_permission": "inventory.add_product",
        "export_permission": "inventory.view_product",
        "back_url_name": "inventory:view_stock",
        "module" : "inventory",
        "prefetch_related": ("sales_taxes", "purchase_taxes"),
    },
}

