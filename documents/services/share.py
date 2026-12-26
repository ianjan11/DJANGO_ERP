"""Signed, expiring public links for a single document (no login needed to open)."""
from django.conf import settings
from django.core import signing

SALT = "documents.share.v1"   # change the suffix to invalidate every link ever issued


def max_age():
    return getattr(settings, "DOCUMENTS_SHARE_MAX_AGE", 7 * 24 * 3600)


def make_token(*, source, pk, company):
    return signing.dumps({"s": source, "p": pk, "c": company.pk}, salt=SALT, compress=True)


def read_token(token):
    """Raises signing.SignatureExpired / signing.BadSignature."""
    return signing.loads(token, salt=SALT, max_age=max_age())