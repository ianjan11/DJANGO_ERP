import itertools

from core.models import Partner
from tests.factories.factory_utils import has_field


class PartnerFactory:
    """A customer/supplier. Only sets fields the Partner model actually has."""
    _counter = itertools.count(1)

    @classmethod
    def create(cls, company=None, **overrides):
        n = next(cls._counter)
        data = {"name": f"Test Partner {n}"}
        if company is not None and has_field(Partner, "company"):
            data["company"] = company
        for flag, value in (("is_active", True), ("is_customer", True), ("is_supplier", True)):
            if has_field(Partner, flag):
                data[flag] = value
        if has_field(Partner, "email"):
            data["email"] = f"partner{n}@example.com"
        data.update(overrides)
        return Partner.objects.create(**data)
