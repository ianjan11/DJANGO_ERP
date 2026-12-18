
from django.core.exceptions import PermissionDenied

from core.utils.company_roles import has_company_permission


# ============================================================
# ACTIVE COMPANY
# ============================================================

def _get_active_company(request):
    """
    Return the active company attached to the request.
    """
    company = getattr(request, "company", None)

    if not company:
        raise PermissionDenied(
            "No active company is selected."
        )

    return company


# ============================================================
# SERVER-SIDE PERMISSION ENFORCEMENT
# ============================================================

def require_core_permission(request, permission):
    """
    Check permission against the active company membership.
    """
    company = _get_active_company(request)

    if not has_company_permission(
        request.user,
        company,
        permission,
    ):
        raise PermissionDenied(
            "You do not have permission to perform this action."
        )

    return company


# ============================================================
# TEMPLATE PERMISSIONS
# ============================================================

def _core_permissions(request):
    """
    Permissions exposed to Core templates.

    These values control UI visibility only.
    Every protected view must perform its own
    server-side permission check.
    """
    company = _get_active_company(request)

    permission_map = {

        # ----------------------------------------------------
        # COMPANY
        # ----------------------------------------------------

        "can_view_company":
            "core.view_company",

        "can_edit_company":
            "core.change_company",

        # ----------------------------------------------------
        # COMPANY CURRENCY
        # ----------------------------------------------------

        "can_view_company_currency":
            "core.view_companycurrency",

        "can_add_company_currency":
            "core.add_companycurrency",

        "can_edit_company_currency":
            "core.change_companycurrency",

        "can_delete_company_currency":
            "core.delete_companycurrency",

        # ----------------------------------------------------
        # PARTNERS
        # ----------------------------------------------------

        "can_view_partner":
            "core.view_partner",

        "can_create_partner":
            "core.add_partner",

        "can_edit_partner":
            "core.change_partner",

        "can_delete_partner":
            "core.delete_partner",

        # ----------------------------------------------------
        # USERS / COMPANY MEMBERS
        # ----------------------------------------------------

        "can_view_users":
            "users.view_user",

        "can_manage_company_members":
            "users.can_manage_company_members",

        "can_assign_company_roles":
            "users.can_assign_company_roles",

        "can_deactivate_company_members":
            "users.can_deactivate_company_members",
    }

    return {
        key: has_company_permission(
            request.user,
            company,
            permission,
        )
        for key, permission in permission_map.items()
    }
