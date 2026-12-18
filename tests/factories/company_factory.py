import factory
from core.models import Company, Country, Currency
from core.services.company.company_provisioning import provision_company
import itertools



class CompanyFactory:
    _counter = itertools.count(1)

    @classmethod
    def create(cls, user, **overrides):
        number = next(cls._counter)

        data = {
            "code": f"TEST{number:05d}",
            "name": f"Test Company {number}",
            "parent": None,
            "fiscal_year_start_month": 1,
            "fiscal_year_start_day": 1,
            "lock_date": None,
            "tax_lock_date": None,
            "is_active": True,
            "vat": None,
            "street": "",
            "city": "",
            "email": "",
            "phone": "",
        }

        currency, _ = Currency.objects.get_or_create(
            code="TZS",
            defaults={"name": "Tanzanian Shilling", "symbol": "TSh"},
        )
        country, _ = Country.objects.get_or_create(
            code="TZ",
            defaults={"name": "Tanzania", "currency": currency},
        )

        data.update(overrides)

        company = provision_company(
            code=data["code"],
            name=data["name"],
            country=country,
            user=user,
            currency=currency,
        )

        company.parent = data["parent"]
        company.fiscal_year_start_month = data["fiscal_year_start_month"]
        company.fiscal_year_start_day = data["fiscal_year_start_day"]
        company.lock_date = data["lock_date"]
        company.tax_lock_date = data["tax_lock_date"]
        company.is_active = data["is_active"]

        company.save()

        partner = company.partner
        partner.tax_id = data["vat"]
        partner.address = data["street"]
        partner.city = data["city"]
        partner.email = data["email"]
        partner.phone = data["phone"]
        partner.save()

        return company
