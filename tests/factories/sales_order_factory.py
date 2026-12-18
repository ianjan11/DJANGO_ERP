from decimal import Decimal

from sales.models import SalesOrder, SalesOrderLine
from tests.factories.accounting_helpers import get_payment_term
from tests.factories.factory_utils import has_field, parse_line, to_decimal
from tests.factories.partner_factory import PartnerFactory
from tests.factories.stock_helpers import get_warehouse


class SalesOrderFactory:
    """
        order = SalesOrderFactory.create(
            company=self.company, user=self.user,
            lines=[(product, 5), (other, 2, Decimal("80"))],   # (product, qty[, price])
            state="confirmed",              # "draft" | "sent" | "confirmed"
        )

    The sales state machine is DRAFT -> SENT -> CONFIRMED, so "confirmed" sends the order first
    (exactly what send_order_view does) and then calls confirm_sales_order().

    Line price defaults to product.default_price; line.product_cost is copied from
    product.product_cost (the ProductFactory cost). `taxes=[...]` on a dict line is supported.
    """

    @classmethod
    def create(cls, company, lines=None, partner=None, warehouse=None, user=None,
               state="draft", **overrides):
        data = {
            "company": company,
            "partner": partner or PartnerFactory.create(company),
            "fulfillment_location": warehouse or get_warehouse(company),
            "currency": company.currency,
            "payment_term": get_payment_term(company),
            "created_by": user,
        }
        data.update(overrides)
        order = SalesOrder.objects.create(**data)

        for item in lines or []:
            cls.add_line(order, item)

        if state not in ("draft", "sent", "confirmed"):
            raise ValueError(f"state must be draft, sent or confirmed, got {state!r}")

        if state in ("sent", "confirmed"):
            cls._send(order)
        if state == "confirmed":
            from sales.services.sales_order_service.sales_order_confirm import confirm_sales_order
            confirm_sales_order(order)

        order.refresh_from_db()
        return order

    @staticmethod
    def _send(order):
        """DRAFT -> SENT through the state service, persisted like send_order_view does."""
        from sales.services.sales_order_service.sales_order_state_service import (
            SalesOrdersStateService)
        state_service = SalesOrdersStateService()
        result = state_service.transition(order, state_service.SENT)
        if not result.get("success"):
            raise ValueError(f"Cannot send the sales order: {result.get('errors')}")
        order.save(update_fields=["status", "updated_at"])

    @classmethod
    def add_line(cls, order, item):
        data = parse_line(item)
        product = data["product"]
        taxes = data.pop("taxes", None)
        price = data.pop("price_unit", None)
        data["quantity"] = to_decimal(data["quantity"])
        data["price_unit"] = to_decimal(price if price is not None else product.default_price)
        data.setdefault("product_cost", product.product_cost)
        if has_field(SalesOrderLine, "product_uom") and product.uom_id:
            data.setdefault("product_uom", product.uom)
        if has_field(SalesOrderLine, "discount_percent"):
            data.setdefault("discount_percent", Decimal("0"))
        line = SalesOrderLine.objects.create(sales_order=order, **data)
        if taxes:
            line.taxes.set(taxes)
        return line