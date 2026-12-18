from decimal import Decimal
from unittest import mock

from django.db.models import Sum

from inventory.models import StockQuant
from tests.base.test_cases import CompanyTestCase
from tests.factories.product_factory import ProductFactory
from tests.factories.stock_helpers import get_warehouse


class StockTestCase(CompanyTestCase):
    """Company + warehouse + one storable product, with cost valuation stubbed out.

    Picking.validate() calls value_completed_moves(), which belongs to the
    valuation service. It is stubbed here so picking/move tests only exercise
    stock logic. Set `patch_valuation = False` on a subclass to test valuation.
    """

    patch_valuation = True

    def setUp(self):
        super().setUp()
        self.warehouse = get_warehouse(self.company)
        self.stock = self.warehouse.lot_stock
        self.product = ProductFactory.create(company=self.company)

        if self.patch_valuation:
            patcher = mock.patch(
                "inventory.services.cost_and_valuation.move_valuation.value_completed_moves",
                return_value=[],
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    def on_hand(self, product=None, location=None):
        total = StockQuant.objects.filter(
            product=product or self.product,
            location=location or self.stock,
        ).aggregate(t=Sum("quantity"))["t"]
        return total or Decimal("0")