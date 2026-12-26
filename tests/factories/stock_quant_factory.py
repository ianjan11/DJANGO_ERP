from decimal import Decimal
from django.db import transaction
from inventory.forms import StockRelocateForm, PhysicalAdjustmentForm
from inventory.models import StockQuant
from tests.factories.product_factory import ProductFactory
from tests.factories.stock_helpers import get_warehouse, to_decimal


class StockQuantFactory:
    """
    Creates on-hand stock through StockQuant.apply().

    Calling create() repeatedly for the same product/location
    adds to the existing quantity.
    """

    @classmethod
    def create(
        cls,
        product=None,
        location=None,
        quantity=10,
        lot=None,
        package=None,
        reserved_quantity=0,
        company=None,
        warehouse=None,
        in_date=None,
    ):
        if product is not None and company is None:
            company = product.company

        if product is None:
            product = ProductFactory.create(company=company)

        company = company or product.company

        if location is None:
            warehouse = warehouse or get_warehouse(company)
            location = warehouse.lot_stock

        if location.company_id != company.pk:
            raise ValueError("Stock location must belong to the product company.")

        with transaction.atomic():
            StockQuant.apply(
                product.pk,
                location,
                to_decimal(quantity),
                lot=lot,
                package=package,
            )

            quant = StockQuant.objects.get(
                product=product,
                location=location,
                lot=lot,
                package=package,
            )

            if reserved_quantity:
                reserved = to_decimal(reserved_quantity)

                if reserved < 0:
                    raise ValueError("Reserved quantity cannot be negative.")

                quant.reserved_quantity = reserved
                quant.save(update_fields=["reserved_quantity"])

        return quant

    @staticmethod
    def _pk(value):
        return "" if value is None else str(value.pk)

    @staticmethod
    def _text(value):
        return "" if value is None else str(value)

    @classmethod
    def build_relocate_post_data(
        cls,
        destination_location,
        reason="",
    ):
        return {
            "destination_location": cls._pk(destination_location),
            "reason": cls._text(reason),
        }

    @classmethod
    def build_adjust_post_data(
        cls,
        counted_quantity,
        expected_quantity,
        reason="",
    ):
        return {
            "counted_quantity": cls._text(counted_quantity),
            "expected_quantity": cls._text(expected_quantity),
            "reason": cls._text(reason),
        }

    @classmethod
    def build_relocate_form(
        cls,
        company,
        destination_location,
        quant=None,
        **overrides,
    ):
        data = cls.build_relocate_post_data(
            destination_location=destination_location,
            **overrides,
        )

        return StockRelocateForm(
            data=data,
            company=company,
            quant=quant,
        )

    @classmethod
    def build_adjust_form(
        cls,
        counted_quantity,
        expected_quantity,
        **overrides,
    ):
        data = cls.build_adjust_post_data(
            counted_quantity=counted_quantity,
            expected_quantity=expected_quantity,
            **overrides,
        )

        return PhysicalAdjustmentForm(data=data)
