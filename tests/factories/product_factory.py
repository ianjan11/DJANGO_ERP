from decimal import Decimal

import factory

from inventory.forms.product_form import ProductForm
from inventory.models import Product, ProductsCategory, Uom


class UomFactory:
    """
    UoMs are seeded by a data migration, so tests look them up instead of creating them.
    """

    @classmethod
    def get(cls, company=None, name="Unit"):
        uom = Uom.objects.filter(name__iexact=name).first()
        if uom is None:
            raise Uom.DoesNotExist(
                f'Seeded UoM "{name}" not found. Check the data migration '
                "or pass the correct name."
            )
        return uom

    @classmethod
    def fractional(cls):
        """Any seeded UoM that is not whole-unit (rounding != 1), or None."""
        return Uom.objects.exclude(rounding=Decimal("1")).first()


class ProductsCategoryFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = ProductsCategory

    company = None
    parent = None
    name = factory.Sequence(lambda n: f"Category {n + 1}")
    is_active = True


class ProductFactory(factory.django.DjangoModelFactory):
    """
    Factory for Product instances and valid POST data for ProductForm.

    Defaults to a storable product with MANUAL valuation, so no accounting
    accounts are needed. Pass inventory_valuation="automated" together with a
    category that has a valuation account to exercise the automated path.
    """

    class Meta:
        model = Product

    company = None
    name = factory.Sequence(lambda n: f"Product {n + 1}")
    sku = factory.Sequence(lambda n: f"SKU-{n + 1:05d}")
    barcode = None
    description = ""
    product_type = "storable"
    category = factory.LazyAttribute(
        lambda o: ProductsCategoryFactory.create(company=o.company)
    )
    tracking = Product.Tracking.NONE
    uom = factory.LazyAttribute(
        lambda o: UomFactory.get(company=o.company)
        if o.product_type in ("storable", "consumable")
        else None
    )
    uom_po = None  # Product.save() defaults it to uom
    default_price = Decimal("100.00")
    product_cost = Decimal("25.00")
    max_discount_percent = Decimal("0")
    costing_method = "average"
    inventory_valuation = "manual"
    purchase_method = "receive"
    sales_invoicing_method = "order"
    return_invoicing_method = "receiving"

    @classmethod
    def build_post_data(cls, **overrides):
        """Plain dict suitable for `ProductForm(data=..., company=...)`."""
        stub = cls.build(**overrides)

        def pk(obj):
            return "" if obj is None else str(obj.pk)

        def text(value):
            return "" if value is None else str(value)

        payload = {
            "name": stub.name,
            "sku": stub.sku,
            "barcode": text(stub.barcode),
            "description": text(stub.description),
            "product_type": stub.product_type,
            "category": pk(stub.category),
            "tracking": stub.tracking,
            "uom": pk(stub.uom),
            "uom_po": pk(stub.uom_po),
            "default_price": text(stub.default_price),
            "max_discount_percent": text(stub.max_discount_percent),
            "inventory_valuation": stub.inventory_valuation,
            "purchase_method": stub.purchase_method,
            "sales_invoicing_method": stub.sales_invoicing_method,
            "return_invoicing_method": stub.return_invoicing_method,
            # declared on the form, not bound to model fields
            "costing_method": stub.costing_method,
            "product_cost": text(stub.product_cost),
        }
        return payload

    @classmethod
    def build_form(cls, company, **overrides):
        """Instantiated ProductForm ready for `.is_valid()` / `.save()`."""
        data = cls.build_post_data(company=company, **overrides)
        return ProductForm(data=data, company=company)

    @factory.post_generation
    def sales_taxes(self, create, extracted, **kwargs):
        if create and extracted:
            self.sales_taxes.set(extracted)

    @factory.post_generation
    def purchase_taxes(self, create, extracted, **kwargs):
        if create and extracted:
            self.purchase_taxes.set(extracted)