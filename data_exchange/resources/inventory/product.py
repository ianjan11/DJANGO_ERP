from decimal import Decimal
from import_export import fields
from accounting.models import Tax
from data_exchange.exceptions import ExportError
from data_exchange.importers.mixins import BlankToNullMixin
from data_exchange.resources.base import CompanyResource
from data_exchange.resources.widgets.M2M_widget import CompanyManyToManyWidget
from data_exchange.resources.widgets.product_widgets import (
    CompanyCategoryWidget,
    SystemUomWidget,
)
from inventory.models import Product
from django.core.exceptions import FieldDoesNotExist

_PRODUCT_FIELDS = (
    "sku", "name", "barcode", "description", "product_type", "category",
    "tracking", "uom", "uom_po", "default_price", "max_discount_percent",
    "costing_method", "inventory_valuation", "purchase_method",
    "sales_invoicing_method", "return_invoicing_method", "weight", "volume",
    "is_active",          # NOTE: Product has no is_active field, see end
    "sales_taxes",
    "purchase_taxes",
)


class ProductResource(BlankToNullMixin, CompanyResource):

    category = fields.Field(
        column_name="category", attribute="category",
        widget=CompanyCategoryWidget(),

    )
    uom = fields.Field(
        column_name="uom", attribute="uom", widget=SystemUomWidget(),
    )
    uom_po = fields.Field(
        column_name="uom_po", attribute="uom_po", widget=SystemUomWidget(),
    )

    class Meta:
        model = Product
        fields = _PRODUCT_FIELDS
        export_order = _PRODUCT_FIELDS
        import_id_fields = ("sku",)
        skip_unchanged = True
        report_skipped = True

    # Keys MUST equal resource field names.
    EXPORT_FIELDS = {
        "sku": "SKU",
        "name": "Product Name",
        "barcode": "Barcode",
        "description": "Description",
        "product_type": "Product Type",
        "category": "Category",
        "tracking": "Tracking",
        "uom": "Storage Unit of Measure",
        "uom_po": "Purchase Unit of Measure",
        "default_price": "Selling Price",
        "max_discount_percent": "Maximum Discount (%)",
        "costing_method": "Costing Method",
        "inventory_valuation": "Inventory Valuation",
        "purchase_method": "Purchase Method",
        "sales_invoicing_method": "Sales Invoicing Policy",
        "return_invoicing_method": "Return Invoicing Policy",
        "weight": "Weight",
        "volume": "Volume",
        "sales_taxes": "Sales Taxes",
        "purchase_taxes": "Purchase Taxes",
    }

    EXPORT_FIELD_PERMISSIONS = {
        "default_price": "inventory.export_pricing",
        "max_discount_percent": "inventory.export_pricing",
        "costing_method": "inventory.export_costing",
        "inventory_valuation": "inventory.export_costing",
        "sales_taxes": "inventory.export_taxes",
        "purchase_taxes": "inventory.export_taxes",
    }

    EXPORT_TEMPLATES = {
        "all": {"label": "All Product Fields", "fields": None, "format": "xlsx"},

        "import_compatible": {
            "label": "Import-Compatible Product Template",
            "fields": [
                "sku", "name", "barcode", "description", "product_type",
                "category", "tracking", "uom", "uom_po", "default_price",
                "max_discount_percent", "costing_method",
                "inventory_valuation", "purchase_method",
                "sales_invoicing_method", "return_invoicing_method",
                "weight", "volume",
                "sales_taxes", "purchase_taxes",
            ],
            "format": "xlsx",
            "blank": True,
        },

        "basic": {
            "label": "Basic Product Information",
            "fields": ["sku", "name", "barcode", "description",
                       "product_type", "category", "tracking",
                       "uom", "uom_po", "is_active"],
            "format": "xlsx",
        },
        "pricing": {
            "label": "Pricing & Discounts",
            "fields": ["sku", "name", "default_price", "max_discount_percent"],
            "format": "xlsx",
        },
        "taxes": {
            "label": "Sales & Purchase Taxes",
            "fields": ["sku", "name", "sales_taxes", "purchase_taxes"],
            "format": "xlsx",
        },
        "inventory": {
            "label": "Inventory Configuration",
            "fields": ["sku", "name", "product_type", "tracking", "uom",
                       "uom_po", "costing_method", "inventory_valuation"],
            "format": "xlsx",
        },
        "sales": {
            "label": "Sales & Purchasing Policies",
            "fields": ["sku", "name", "purchase_method",
                       "sales_invoicing_method", "return_invoicing_method"],
            "format": "xlsx",
        },
    }

    DEFAULT_EXPORT_TEMPLATE = "all"

    def __init__(self, *args, company=None, selected_export_fields=None, **kwargs):
        if company is None:                      # fail closed
            raise ValueError("An active company is required.")
        super().__init__(*args, company=company, **kwargs)
        self.selected_export_fields = selected_export_fields

        self.fields["category"].widget.company = company
        # self.fields is a per-instance copy, so this is safe per request.
        for name in ("sales_taxes", "purchase_taxes"):
            self.fields[name].widget = CompanyManyToManyWidget(
                Tax, company, field="name"
            )

    def get_export_order(self):
        if self.selected_export_fields is None:
            return super().get_export_order()
        allowed = set(self.EXPORT_FIELDS)
        selected = [n for n in self.selected_export_fields
                    if n in allowed and n in self.fields]
        if not selected:
            raise ExportError("Select at least one export field.")
        return tuple(selected)

    def before_save_instance(self, instance, row, **kwargs):
        super().before_save_instance(instance, row, **kwargs)
        if instance.pk is None and instance.default_price is None:
            instance.default_price = Decimal("0.00")

    def import_field(self, field, instance, row, *args, **kwargs):
        value = row.get(field.column_name)
        if field.column_name in row and (value is None or str(value).strip() == ""):
            try:
                model_field = instance._meta.get_field(field.attribute)
            except FieldDoesNotExist:
                model_field = None
            # Blank cell on a required column: keep the current value
            # (or the model default for a new product).
            if model_field and not model_field.null and not model_field.many_to_many:
                return
        super().import_field(field, instance, row, *args, **kwargs)