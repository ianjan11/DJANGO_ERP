from accounting.models import Journal, PaymentTerm
from tests.factories.factory_utils import has_field

# Journal.type values seen in the code: INVENTORY, CASH, BANK. The others are guesses
# tried in order; adjust to your Journal.type choices if a lookup fails.
JOURNAL_TYPES = {
    "out_invoice": ("SALES", "SALE"),
    "out_refund": ("SALES", "SALE"),
    "in_invoice": ("PURCHASE", "PURCHASES"),
    "in_refund": ("PURCHASE", "PURCHASES"),
    "entry": ("GENERAL", "MISC", "INVENTORY"),
    "payment": ("BANK", "CASH"),
}


def get_journal(company, move_type="entry"):
    candidates = JOURNAL_TYPES.get(move_type, ())
    journal = (Journal.objects.filter(company=company, type__in=candidates).first()
               or Journal.objects.filter(company=company).first())
    if journal is None:
        raise LookupError(
            f"No Journal for company {company}. Provision one in CompanyFactory or pass journal=.")
    return journal


def get_payment_term(company):
    """First existing payment term (company-scoped if the model has a company), else create one."""
    qs = PaymentTerm.objects.all()
    if has_field(PaymentTerm, "company"):
        qs = qs.filter(company=company)
    term = qs.first()
    if term:
        return term
    data = {"name": "Immediate Payment"}
    if has_field(PaymentTerm, "company"):
        data["company"] = company
    return PaymentTerm.objects.create(**data)
