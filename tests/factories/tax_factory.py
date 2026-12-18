import itertools
from decimal import Decimal

from accounting.models import Account, AccountType, Tax


def _tax_account(company):
    account = (Account.objects.filter(company=company, account_type__internal_group="LIABILITY").first()
               or Account.objects.filter(company=company).first())
    if account:
        return account
    account_type, _ = AccountType.objects.get_or_create(
        code="test_tax_liability",
        defaults={"name": "Test Tax Liability", "internal_group": "LIABILITY"},
    )
    return Account.objects.create(
        company=company, code="TAXTEST", name="Tax Payable", account_type=account_type)


class TaxFactory:
    _counter = itertools.count(1)

    @classmethod
    def create(cls, company, name=None, **overrides):
        n = next(cls._counter)
        data = {
            "company": company,
            "name": name or f"Tax {n}",
            "type_tax_use": Tax.TypeTaxUse.SALE,
            "computation": Tax.Computation.PERCENT,
            "rate": Decimal("18.00"),
            "is_active": True,
        }
        data.update(overrides)

        if data["computation"] == Tax.Computation.GROUP:
            data["rate"] = Decimal("0")             # a group has no rate or account
        elif "account" not in data and "account_id" not in data:
            data["account"] = _tax_account(company)

        return Tax.objects.create(**data)