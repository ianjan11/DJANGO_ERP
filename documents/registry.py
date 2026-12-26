from django.core.exceptions import ImproperlyConfigured

from accounting.models import AccountMove, AccountMoveLine, Payment
from inventory.models import StockPicking
from purchases.models import PurchaseOrder
from sales.models import SalesOrder

from documents import context_builders as cb


PDF_ENGINES = {
    "WEASYPRINT": "weasyprint",
    "REPORTLAB": "reportlab",   # reserved, not wired yet
}

# Per-source options
#   model / label / engine / template ........ required
#   company_field ............................ FK to Company (default "company"); validated at import
#   permission ............................... default "<app>.view_<model>"
#   queryset_filter .......................... extra .filter(**kwargs) on the document queryset
#   select_related ........................... for the document
#   line_relation / line_items ............... where the lines live / which line_type values to print
#                                              (line_relation=None: document has no lines, builder supplies its own rows)
#   line_select_related ...................... for the lines
#   line_prefetch ............................ prefetch_related for the lines (e.g. taxes)
#   context_builder .......................... fn(company, doc, items) -> dict
#   shareable ................................ may a signed public link be issued?
SOURCE_REGISTRY = {

    "sales_order": {
        "label": "Sales Order",
        "model": SalesOrder,
        "engine": PDF_ENGINES["WEASYPRINT"],
        "template": "documents/sales/order.html",
        "line_prefetch": ("taxes",),
        "select_related": ("partner", "currency", "fulfillment_location", "payment_term"),
        "line_relation": "lines",
        "line_items": "all",
        "line_select_related": ("product",),
        "context_builder": cb.sales_order_context,
        "shareable": True,
        "permission": "sales.view_salesorder",
    },

    "purchase_order": {
        "label": "Purchase Order",
        "model": PurchaseOrder,
        "engine": PDF_ENGINES["WEASYPRINT"],
        "template": "documents/purchases/order.html",
        "line_prefetch": ("taxes",),
        "select_related": ("partner", "currency", "fulfillment_location", "payment_term"),
        "line_relation": "lines",
        "line_items": "all",
        "line_select_related": ("product",),
        "context_builder": cb.purchase_order_context,
        "shareable": True,
        "permission": "purchases.view_purchaseorder",

    },

    "inventory": {
        "label": "Transfer",
        "model": StockPicking,
        "engine": PDF_ENGINES["WEASYPRINT"],
        "template": "documents/inventory/picking.html",
        "select_related": ("partner", "picking_type", "warehouse", "source_location", "dest_location"),
        "line_relation": "moves",          # StockPicking has no `lines`
        "line_items": "all",
        "line_select_related": ("product",),
        "context_builder": cb.picking_context,
        "shareable": True,      # delivery notes / receipts are routinely sent to partners
        "permission": "inventory.view_stockpicking",
    },

    "invoices": {
        "label": "Invoice",
        "model": AccountMove,
        "engine": PDF_ENGINES["WEASYPRINT"],
        "template": "documents/accounting/invoice.html",
        "line_prefetch": ("taxes",),
        "queryset_filter": {"move_type__in": AccountMove.INVOICE_TYPES},
        "select_related": ("partner", "currency", "journal", "payment_term"),
        "line_relation": "lines",
        "line_items": AccountMoveLine.LineType.PRODUCT,
        "line_select_related": ("product",),
        "context_builder": cb.invoice_context,
        "shareable": True,
        "permission": "accounting.view_accountmove",
    },

    "journal": {
        "label": "Journal Entry",
        "model": AccountMove,
        "engine": PDF_ENGINES["WEASYPRINT"],
        "template": "documents/accounting/journal.html",
        "select_related": ("partner", "currency", "journal"),
        "line_relation": "lines",
        # "all": a journal that skips PRODUCT/ROUNDING lines would not balance on paper.
        "line_items": "all",
        "line_select_related": ("account", "partner"),
        "context_builder": cb.journal_context,
        "shareable": True,      # internal accounting record: set False to hide Share for journals
        "permission": "accounting.view_accountmove",
    },

    "payment": {
        "label": "Payment",
        "model": Payment,
        "engine": PDF_ENGINES["WEASYPRINT"],
        "template": "documents/accounting/payment.html",
        "select_related": ("partner", "currency", "journal", "destination_journal"),
        "line_relation": None,             # allocations are built in the context builder
        "context_builder": cb.payment_context,
        "shareable": True,                 # receipts are routinely sent to the payer
        "permission": "accounting.view_payment",
    },
}


def _validate_registry():
    """Fail at startup, not silently at request time."""
    for key, cfg in SOURCE_REGISTRY.items():
        model = cfg["model"]
        field = cfg.get("company_field", "company")
        try:
            model._meta.get_field(field)
        except Exception:
            raise ImproperlyConfigured(
                f"PDF source '{key}': {model.__name__} has no '{field}' field; "
                "every printable document must be company-scoped.")
        relation = cfg.get("line_relation", "lines")
        if relation is not None and not hasattr(model, relation):
            raise ImproperlyConfigured(
                f"PDF source '{key}': {model.__name__} has no '{relation}' relation.")
        for required in ("label", "engine", "template"):
            if required not in cfg:
                raise ImproperlyConfigured(f"PDF source '{key}' is missing '{required}'.")


_validate_registry()