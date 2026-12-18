from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import transaction

from users.models import CompanyMembership          # adapt: your membership model
from core.roles import ROLE_PERMISSIONS            # adapt: wherever the registry lives

# Roles the creator gets in a company they create. Every registered role by default;
# trim this tuple if you want segregation of duties (e.g. no Sales + Accounting together).
OWNER_ROLE_NAMES = tuple(ROLE_PERMISSIONS)


def has_any_company(user) -> bool:
    return CompanyMembership.objects.filter(user=user).exists()


@transaction.atomic
def assign_owner_roles(user, company):
    """Make `user` an active member of `company` holding every owner role. Idempotent."""
    groups = list(Group.objects.filter(name__in=OWNER_ROLE_NAMES))
    missing = set(OWNER_ROLE_NAMES) - {g.name for g in groups}
    if missing:
        # Fail loudly: silently creating a company nobody can administer is worse.
        raise ValidationError(
            "Roles are not set up (%s). Run the role sync command first." % ", ".join(sorted(missing)))

    membership, _ = CompanyMembership.objects.get_or_create(
        user=user, company=company, defaults={"is_active": True})
    if not membership.is_active:
        membership.is_active = True
        membership.save(update_fields=["is_active"])
    membership.roles.add(*groups)
    return membership