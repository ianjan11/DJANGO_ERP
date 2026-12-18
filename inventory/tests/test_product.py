from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from inventory.models import Product, ProductPrice
from tests.base.test_cases import CompanyTestCase
from tests.factories.product_factory import (
    ProductFactory,
    ProductsCategoryFactory,
    UomFactory,
)

class ProductCreationTests(CompanyTestCase):

    def test_create_storable_product(self):
        product = ProductFactory.create(company=self.company, name="Paint 20L")

        self.assertIsNotNone(product.pk)
        self.assertEqual(product.company, self.company)
        self.assertEqual(product.product_type, "storable")
        self.assertTrue(product.is_stockable)
        self.assertEqual(product.tracking, Product.Tracking.NONE)

    def test_purchase_uom_defaults_to_storage_uom(self):
        product = ProductFactory.create(company=self.company)

        self.assertEqual(product.uom_po_id, product.uom_id)

    def test_service_product_needs_no_uom(self):
        product = ProductFactory.create(company=self.company, product_type="service")

        self.assertIsNone(product.uom)
        self.assertFalse(product.is_stockable)

    def test_is_stockable_by_type(self):
        cases = {"storable": True, "consumable": True, "service": False}
        for product_type, expected in cases.items():
            with self.subTest(product_type=product_type):
                product = ProductFactory.create(
                    company=self.company, product_type=product_type
                )
                self.assertEqual(product.is_stockable, expected)

    def test_new_product_has_no_stock(self):
        product = ProductFactory.create(company=self.company)

        self.assertEqual(product.available_stock(), 0)
        self.assertEqual(product.reserved_stock(), 0)
        self.assertFalse(product.has_open_moves())

class ProductModelValidationTests(CompanyTestCase):

    def test_storable_product_requires_uom(self):
        with self.assertRaises(ValidationError):
            ProductFactory.create(company=self.company, uom=None)

    def test_service_cannot_be_tracked(self):
        with self.assertRaises(ValidationError):
            ProductFactory.create(
                company=self.company,
                product_type="service",
                tracking=Product.Tracking.LOT,
            )

    def test_serial_tracking_requires_whole_unit_uom(self):
        fractional = UomFactory.fractional()
        if fractional is None:
            self.skipTest("No seeded UoM with rounding != 1.")

        with self.assertRaises(ValidationError):
            ProductFactory.create(
                company=self.company,
                uom=fractional,
                tracking=Product.Tracking.SERIAL,
            )

    def test_serial_tracking_allowed_with_whole_unit_uom(self):
        product = ProductFactory.create(
            company=self.company, tracking=Product.Tracking.SERIAL
        )

        self.assertEqual(product.tracking, Product.Tracking.SERIAL)

    def test_sku_must_be_unique(self):
        ProductFactory.create(company=self.company, sku="DUP-1")

        with self.assertRaises(IntegrityError), transaction.atomic():
            ProductFactory.create(company=self.company, sku="DUP-1")

    def test_name_is_unique_case_insensitive(self):
        ProductFactory.create(company=self.company, name="Cement")

        with self.assertRaises(IntegrityError), transaction.atomic():
            ProductFactory.create(company=self.company, name="CEMENT")


class ProductFormTests(CompanyTestCase):

    def test_build_form_is_valid_and_saves(self):
        form = ProductFactory.build_form(
            company=self.company, name="Roofing Sheet", sku="RS-001"
        )

        self.assertTrue(form.is_valid(), form.errors)
        product = form.save()

        self.assertTrue(
            Product.objects.filter(pk=product.pk, company=self.company).exists()
        )
        self.assertEqual(product.costing_method, "average")

    def test_new_product_takes_costing_method_from_form(self):
        form = ProductFactory.build_form(
            company=self.company, costing_method="fifo"
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().costing_method, "fifo")

    def test_duplicate_sku_is_rejected(self):
        ProductFactory.create(company=self.company, sku="SKU-X")

        form = ProductFactory.build_form(company=self.company, sku="sku-x")

        self.assertFalse(form.is_valid())
        self.assertIn("sku", form.errors)

    def test_duplicate_name_is_rejected(self):
        ProductFactory.create(company=self.company, name="Nails")

        form = ProductFactory.build_form(company=self.company, name="nails")

        self.assertFalse(form.is_valid())
        self.assertIn("name", form.errors)

    def test_duplicate_barcode_in_same_company_is_rejected(self):
        ProductFactory.create(company=self.company, barcode="123456")

        form = ProductFactory.build_form(company=self.company, barcode="123456")

        self.assertFalse(form.is_valid())
        self.assertIn("barcode", form.errors)

    def test_blank_barcode_is_saved_as_null(self):
        form = ProductFactory.build_form(company=self.company, barcode="")

        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.save().barcode)

    def test_negative_price_is_rejected(self):
        form = ProductFactory.build_form(
            company=self.company, default_price=Decimal("-1")
        )

        self.assertFalse(form.is_valid())
        self.assertIn("default_price", form.errors)

    def test_max_discount_over_100_is_rejected(self):
        form = ProductFactory.build_form(
            company=self.company, max_discount_percent=Decimal("101")
        )

        self.assertFalse(form.is_valid())
        self.assertIn("max_discount_percent", form.errors)

    def test_price_below_opening_cost_is_rejected(self):
        form = ProductFactory.build_form(
            company=self.company,
            default_price=Decimal("100"),
            product_cost=Decimal("150"),
        )

        self.assertFalse(form.is_valid())
        self.assertIn("default_price", form.errors)

    def test_service_with_tracking_is_rejected(self):
        form = ProductFactory.build_form(
            company=self.company,
            product_type="service",
            tracking=Product.Tracking.LOT,
        )

        self.assertFalse(form.is_valid())
        self.assertIn("tracking", form.errors)

    def test_storable_without_uom_is_rejected(self):
        form = ProductFactory.build_form(company=self.company, uom=None)

        self.assertFalse(form.is_valid())
        self.assertIn("uom", form.errors)

    def test_automated_valuation_needs_category_valuation_account(self):
        category = ProductsCategoryFactory.create(company=self.company)

        form = ProductFactory.build_form(
            company=self.company,
            category=category,
            inventory_valuation="automated",
        )

        self.assertFalse(form.is_valid())
        self.assertIn("category", form.errors)


class ProductPricingTests(CompanyTestCase):

    def test_current_price_falls_back_to_default_price(self):
        product = ProductFactory.create(
            company=self.company, default_price=Decimal("100.00")
        )

        self.assertEqual(product.get_current_price(), Decimal("100.00"))

    def test_current_price_uses_active_price_window(self):
        product = ProductFactory.create(
            company=self.company, default_price=Decimal("100.00")
        )
        today = timezone.localdate()
        ProductPrice.objects.create(
            product=product,
            price=Decimal("80.00"),
            start_date=today - timedelta(days=1),
        )

        self.assertEqual(product.get_current_price(), Decimal("80.00"))

    def test_future_price_is_ignored(self):
        product = ProductFactory.create(
            company=self.company, default_price=Decimal("100.00")
        )
        ProductPrice.objects.create(
            product=product,
            price=Decimal("50.00"),
            start_date=timezone.localdate() + timedelta(days=5),
        )

        self.assertEqual(product.get_current_price(), Decimal("100.00"))

    def test_minimum_price_applies_max_discount(self):
        product = ProductFactory.create(
            company=self.company,
            default_price=Decimal("100.00"),
            max_discount_percent=Decimal("10"),
        )

        self.assertEqual(product.minimum_price(), Decimal("90.00"))

    def test_minimum_price_never_below_cost(self):
        product = ProductFactory.create(
            company=self.company,
            default_price=Decimal("100.00"),
            max_discount_percent=Decimal("50"),
            product_cost=Decimal("80.0000"),
        )

        self.assertEqual(product.minimum_price(), Decimal("80.00"))

    def test_profit_margin(self):
        product = ProductFactory.create(
            company=self.company,
            default_price=Decimal("100.00"),
            product_cost=Decimal("75.0000"),
        )

        self.assertEqual(product.profit_margin, Decimal("25.00"))

    def test_profit_margin_is_none_without_cost(self):
        product = ProductFactory.create(company=self.company, product_cost=None)
        self.assertIsNone(product.profit_margin)