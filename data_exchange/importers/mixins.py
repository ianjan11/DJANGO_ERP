from django.core.exceptions import FieldDoesNotExist
from django.db.models import CharField, TextField


class BlankToNullMixin:
    """
    Nullable text columns store NULL, never ''. Without this an empty barcode is saved
    as '' and the second product with an empty barcode violates UNIQUE(barcode, company).
    Applies to every nullable CharField/TextField on any model, so it also covers future
    importers. Add it first in the bases of CompanyResource:

        class CompanyResource(BlankToNullMixin, resources.ModelResource): ...
    """

    def import_field(self, field, instance, row, *args, **kwargs):
        super().import_field(field, instance, row, *args, **kwargs)
        attr = getattr(field, "attribute", None)
        if not attr or "__" in attr:
            return
        try:
            model_field = instance._meta.get_field(attr)
        except FieldDoesNotExist:
            return
        if (getattr(model_field, "null", False)
                and isinstance(model_field, (CharField, TextField))
                and getattr(instance, attr, None) == ""):
            setattr(instance, attr, None)