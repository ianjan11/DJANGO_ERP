from users.models import CompanyMembership


def has_company_permission(user, company, permission):
    """
    Check whether a user has a permission through
    their active membership in a specific company.
    """

    if not user or not user.is_authenticated:
        return False

    if not company:
        return False

    try:
        app_label, codename = permission.split(".", 1)
    except ValueError:
        return False

    return CompanyMembership.objects.filter(
        user=user,
        company=company,
        is_active=True,
        roles__permissions__content_type__app_label=app_label,
        roles__permissions__codename=codename,
    ).exists()