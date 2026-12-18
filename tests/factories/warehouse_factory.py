
import factory

from inventory.models import Warehouse


class WarehouseFactory(factory.django.DjangoModelFactory):
    """
    Factory for creating complete Warehouse instances and valid POST data
    for WarehouseForm.

    company is required. Use:
        WarehouseFactory.create(company=self.company)
    """

    class Meta:
        model = Warehouse

    company = None

    partner = factory.LazyAttribute(
        lambda obj: getattr(obj.company, "partner", None)
        if obj.company else None
    )

    name = factory.Sequence(lambda n: f"Warehouse {n + 1}")

    code = factory.Sequence(lambda n: f"W{n + 1:04d}")

    sequence = 10
    reception_steps = Warehouse.ReceptionSteps.ONE
    delivery_steps = Warehouse.DeliverySteps.SHIP_ONLY
    active = True

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        if kwargs.get("company") is None and kwargs.get("company_id") is None:
            raise ValueError("WarehouseFactory.create() needs company=...")

        if kwargs.get("code") is not None:
            kwargs["code"] = str(kwargs["code"]).strip().upper()

        return super()._create(model_class, *args, **kwargs)

    @classmethod
    def build_post_data(cls, **overrides):
        """
        Generate raw POST data without saving a Warehouse.

        Raw override values are preserved so form cleaning is tested.
        """
        build_kwargs = dict(overrides)

        company = build_kwargs.get("company")
        if company is not None:
            build_kwargs.setdefault(
                "partner",
                getattr(company, "partner", None),
            )

        stub = cls.build(**build_kwargs)

        payload = {
            "name": stub.name,
            "code": stub.code,
            "sequence": str(stub.sequence),
            "reception_steps": str(stub.reception_steps),
            "delivery_steps": str(stub.delivery_steps),
        }

        if stub.active:
            payload["active"] = "on"

        for key, value in overrides.items():
            if key in (
                "name",
                "code",
                "sequence",
                "reception_steps",
                "delivery_steps",
            ):
                payload[key] = "" if value is None else str(value)

            elif key == "active":
                if value:
                    payload["active"] = "on"
                else:
                    payload.pop("active", None)

        return payload

    @classmethod
    def build_form(cls, company, **overrides):
        """Return a WarehouseForm ready for validation or saving."""
        from inventory.forms.warehouse_form import WarehouseForm

        data = cls.build_post_data(company=company, **overrides)
        return WarehouseForm(data=data, company=company)
