from import_export.widgets import ForeignKeyWidget
from inventory.models import ProductsCategory, Uom


class CompanyCategoryWidget(ForeignKeyWidget):

    def __init__(self, company=None, **kwargs):
        super().__init__(ProductsCategory, field="name", **kwargs)
        self.company = company

    def get_queryset(self, value, row, *args, **kwargs):
        if self.company is None:
            return ProductsCategory.objects.none()

        return ProductsCategory.objects.filter(
            company=self.company
        )


class SystemUomWidget(ForeignKeyWidget):

    def __init__(self, **kwargs):
        super().__init__(Uom, field="name", **kwargs)

    def get_queryset(self, value, row, *args, **kwargs):
        return Uom.objects.all()
