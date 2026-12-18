from data_exchange.importers.base import BaseImporter
from inventory.models import Product

# Replaces the old FIELD_MAPPINGS / ProductImportService in product_import.py
FIELD_MAPPINGS = {
    "id": {
        "label": "ID",
        "aliases": [
            "id", "record_id", "product_id", "item_id",
            "external_id",
        ],
        "required": False,
        "readonly": True,
        "type": "integer",
    },

    "name": {
        "label": "Product Name",
        "aliases": [
            "name", "product_name", "item_name",
            "item_description", "product_description",
            "description", "display_name", "title",
            "goods_description",
        ],
        "required": True,
        "type": "string",
    },

    "sku": {
        "label": "Internal Reference",
        "aliases": [
            "sku", "stock_keeping_unit", "item_code",
            "product_code", "item_number", "product_number",
            "part_number", "part_no", "article_number",
            "material_number", "internal_reference",
            "internal_code", "reference",
        ],
        "required": True,
        "type": "string",
    },

    "barcode": {
        "label": "Barcode",
        "aliases": [
            "barcode", "bar_code", "ean", "ean13",
            "ean_13", "ean8", "ean_8", "upc",
            "upc_a", "upc_e", "gtin", "gtin8",
            "gtin12", "gtin13", "gtin14",
        ],
        "required": False,
        "type": "string",
    },

    "description": {
        "label": "Internal Description",
        "aliases": [
            "description", "internal_description",
            "product_description", "item_description",
            "notes", "details",
        ],
        "required": False,
        "type": "string",
    },

    "product_type": {
        "label": "Product Type",
        "aliases": [
            "product_type", "item_type", "type",
            "product_kind", "goods_type",
            "inventory_type", "stock_type",
        ],
        "required": True,
        "type": "choice",
        "choices": ["storable", "consumable", "service"],
    },

    "category": {
        "label": "Product Category",
        "aliases": [
            "category", "product_category", "item_category",
            "product_group", "item_group", "goods_category",
            "merchandise_category", "classification",
            "product_class",
        ],
        "required": True,
        "type": "relation",
        "lookup": "category",
    },

    "uom": {
        "label": "Unit of Measure",
        "aliases": [
            "uom", "unit", "unit_of_measure",
            "unit_of_measurement", "base_unit",
            "stock_unit", "inventory_unit",
            "measure_unit", "measurement_unit",
            "quantity_unit", "storage_unit_of_measure",
        ],
        "required": True,
        "type": "relation",
        "lookup": "uom",
    },

    "uom_po": {
        "label": "Purchase Unit of Measure",
        "aliases": [
            "uom_po", "purchase_uom", "purchase_unit",
            "purchase_unit_of_measure",
            "purchase_unit_of_measurement",
            "buying_unit", "procurement_unit",
        ],
        "required": False,
        "type": "relation",
        "lookup": "uom",
    },

    "tracking": {
        "label": "Tracking",
        "aliases": [
            "tracking", "tracking_method",
            "product_tracking", "inventory_tracking",
            "lot_tracking", "serial_tracking",
        ],
        "required": False,
        "type": "choice",
        "choices": ["none", "lot", "serial"],
    },

    "default_price": {
        "label": "Selling Price",
        "aliases": [
            "default_price", "selling_price",
            "sale_price", "sales_price", "retail_price",
            "unit_price", "list_price", "trade_price",
            "market_price", "customer_price",
            "public_price", "price",
        ],
        "required": False,
        "type": "decimal",
        "min": 0,
    },

    "max_discount_percent": {
        "label": "Maximum Discount (%)",
        "aliases": [
            "max_discount_percent", "maximum_discount",
            "maximum_discount_percent", "discount_limit",
            "max_discount", "discount_percentage",
        ],
        "required": False,
        "type": "decimal",
        "min": 0,
        "max": 100,
    },

    "costing_method": {
        "label": "Costing Method",
        "aliases": [
            "costing_method", "cost_method",
            "inventory_costing", "valuation_cost_method",
        ],
        "required": False,
        "type": "choice",
        "choices": ["manual", "fifo", "average"],
    },

    "inventory_valuation": {
        "label": "Inventory Valuation",
        "aliases": [
            "inventory_valuation", "valuation_method",
            "stock_valuation", "accounting_valuation",
        ],
        "required": False,
        "type": "choice",
        "choices": ["manual", "automated"],
    },

    "purchase_method": {
        "label": "Purchase Method",
        "aliases": [
            "purchase_method", "procurement_method",
            "receipt_method", "purchasing_method",
        ],
        "required": False,
        "type": "choice",
        "choices": ["purchase", "receive"],
    },

    "sales_invoicing_method": {
        "label": "Sales Invoicing Policy",
        "aliases": [
            "sales_invoicing_method", "invoicing_policy",
            "sales_invoice_policy", "invoice_policy",
            "sales_billing_policy",
        ],
        "required": False,
        "type": "choice",
        "choices": ["order", "delivery"],
    },

    "return_invoicing_method": {
        "label": "Return Invoicing Policy",
        "aliases": [
            "return_invoicing_method", "return_invoice_policy",
            "refund_policy", "return_billing_policy",
        ],
        "required": False,
        "type": "choice",
        "choices": ["receiving"],
    },

    "weight": {
        "label": "Weight",
        "aliases": [
            "weight", "product_weight", "item_weight",
            "net_weight",
        ],
        "required": False,
        "type": "decimal",
        "min": 0,
    },

    "volume": {
        "label": "Volume",
        "aliases": [
            "volume", "product_volume", "item_volume",
            "cubic_volume",
        ],
        "required": False,
        "type": "decimal",
        "min": 0,
    },

    "sales_taxes": {
        "label": "Sales Taxes",
        "aliases": [
            "sales_taxes", "sales_tax", "sale_taxes", "sale_tax",
            "output_tax", "output_taxes", "customer_taxes",
            "customer_tax", "selling_tax", "vat_sales",
        ],
        "required": False,
        "type": "relation",
        "lookup": "tax",
        "multiple": True,  # comma or semicolon separated tax codes
    },

    "purchase_taxes": {
        "label": "Purchase Taxes",
        "aliases": [
            "purchase_taxes", "purchase_tax", "purchasing_tax",
            "input_tax", "input_taxes", "vendor_taxes", "vendor_tax",
            "supplier_taxes", "supplier_tax", "vat_purchase",
        ],
        "required": False,
        "type": "relation",
        "lookup": "tax",
        "multiple": True,
    },
}


class ProductImporter(BaseImporter):
    resource_key = "products"
    MODEL = Product                    # enables automatic unique-field checks (barcode, name, ...)
    FIELD_MAPPINGS = FIELD_MAPPINGS
    EXCLUDED_FIELDS = frozenset({"inventory_valuation"})   # computed, export-only
    UNIQUE_KEY = "sku"

    UPDATE_PERMISSION = "inventory.change_product"

    FIELD_PERMISSIONS = {
        "default_price": "inventory.import_pricing",
        "max_discount_percent": "inventory.import_pricing",
        "costing_method": "inventory.import_costing",
        "sales_taxes": "inventory.import_taxes",
        "purchase_taxes": "inventory.import_taxes",
    }


    def get_choices(self, target):
        if target != "product_type":
            return {}
        out = {}
        for value, label in Product._meta.get_field("product_type").choices:
            out[str(value).lower()] = value
            out[str(label).lower()] = value
        return out

    def validate_row(self, data):
        # Product-specific hard rules go here (type conversion/min values are in the base).
        return []

    def get_existing_keys(self, keys):
        return set(
            Product.objects.filter(company=self.company, sku__in=keys)
            .values_list("sku", flat=True)
        )

