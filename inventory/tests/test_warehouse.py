from inventory.models import Warehouse
from tests.base.test_cases import CompanyTestCase
from tests.factories.warehouse_factory import WarehouseFactory


class WarehouseCreationTests(CompanyTestCase):

    def test_create_warehouse_with_company(self):
        warehouse = WarehouseFactory.create(
            company=self.company,
            name="Central Warehouse",
            code="wh1",
        )

        self.assertIsNotNone(warehouse.pk)
        self.assertEqual(warehouse.company, self.company)
        self.assertEqual(warehouse.code, "WH1")
        self.assertEqual(warehouse.partner, self.company.partner)

    def test_warehouse_belongs_to_correct_company(self):
        warehouse = WarehouseFactory.create(company=self.company)

        self.assertEqual(warehouse.company_id, self.company.pk)

    def test_create_without_company_raises(self):
        with self.assertRaises(ValueError):
            WarehouseFactory.create(name="Orphan")

    def test_creating_warehouse_builds_locations_and_picking_types(self):
        warehouse = WarehouseFactory.create(company=self.company, code="wh7")

        self.assertIsNotNone(warehouse.view_location_id)
        self.assertIsNotNone(warehouse.lot_stock_id)
        self.assertEqual(warehouse.lot_stock.complete_name, "WH7/Stock")
        self.assertEqual(warehouse.picking_types.count(), 9)
        for field in Warehouse.PICKING_TYPE_FIELDS:
            self.assertIsNotNone(getattr(warehouse, f"{field}_id"), field)

class WarehouseFormTests(CompanyTestCase):

    def test_build_form_is_valid(self):
        form = WarehouseFactory.build_form(
            company=self.company,
            name="Secondary Warehouse",
            code="WH2",
        )

        self.assertTrue(form.is_valid(), form.errors)

        warehouse = form.save()

        self.assertTrue(
            Warehouse.objects.filter(pk=warehouse.pk, company=self.company).exists()
        )
        self.assertEqual(warehouse.partner, self.company.partner)

    def test_form_normalizes_code(self):
        form = WarehouseFactory.build_form(company=self.company, code="  wh-c ")

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["code"], "WH-C")
        self.assertEqual(form.save().code, "WH-C")

    def test_form_rejects_duplicate_code_in_same_company(self):
        WarehouseFactory.create(company=self.company, code="DUP")

        form = WarehouseFactory.build_form(company=self.company, code="dup")

        self.assertFalse(form.is_valid())
        self.assertIn("code", form.errors)

    def test_form_rejects_code_longer_than_five_chars(self):
        form = WarehouseFactory.build_form(company=self.company, code="WH-CENTRAL")

        self.assertFalse(form.is_valid())
        self.assertIn("code", form.errors)