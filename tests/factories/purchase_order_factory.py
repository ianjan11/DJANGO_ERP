from decimal import Decimal

from purchases.models import PurchaseOrder, PurchaseOrderLine
from tests.factories.accounting_helpers import get_payment_term
from tests.factories.factory_utils import has_field, parse_line, to_decimal
from tests.factories.partner_factory import PartnerFactory
from tests.factories.stock_helpers import get_warehouse
from tests.factories.user_factory import UserFactory


class PurchaseOrderFactory:
    """
        order = PurchaseOrderFactory.create(
            company=self.company, user=self.user,
            lines=[(product, 10), (other, 4, Decimal("12.50"))],
            state="confirmed",     # runs PurchaseOrder.confirm() -> receipts
        )

    Line price defaults to product.product_cost (the ProductFactory cost), so the PO cost
    equals the stock cost and receipts carry no price variance.
    """

    @classmethod
    def create(cls, company, lines=None, partner=None, warehouse=None, user=None,
               state="draft", **overrides):
        if state not in ("draft", "confirmed"):
            raise ValueError(f"state must be draft or confirmed, got {state!r}")

        data = {
            "company": company,
            "partner": partner or PartnerFactory.create(company),
            "fulfillment_location": warehouse or get_warehouse(company),
            "currency": company.currency,
            "payment_term": get_payment_term(company),
            "created_by": user or UserFactory.create(),  # NOT NULL on the model
        }
        data.update(overrides)
        order = PurchaseOrder.objects.create(**data)

        for item in lines or []:
            cls.add_line(order, item)

        if state == "confirmed":
            order.confirm()
            order.refresh_from_db()

        return order

    @classmethod
    def add_line(cls, order, item):
        data = parse_line(item)
        product = data["product"]
        taxes = data.pop("taxes", None)
        price = data.pop("price_unit", None)
        if price is None:
            price = product.product_cost if product.product_cost is not None else product.default_price
        data["quantity"] = to_decimal(data["quantity"])
        data["price_unit"] = to_decimal(price)
        if has_field(PurchaseOrderLine, "product_uom") and product.uom_id:
            data.setdefault("product_uom", product.uom)
        if has_field(PurchaseOrderLine, "discount_percent"):
            data.setdefault("discount_percent", Decimal("0"))
        line = PurchaseOrderLine.objects.create(purchase_order=order, **data)
        if taxes:
            line.taxes.set(taxes)
        return line
