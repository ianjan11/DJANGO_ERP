
from django.core.exceptions import PermissionDenied

from core.utils.company_roles import has_company_permission


# ============================================================
# PURCHASE PERMISSION ENFORCEMENT
# ============================================================

def require_purchase_permission(request, permission):
    """
    Enforce a purchase permission against the active company.

    Always use request.company so permissions are evaluated
    against the company currently selected by the user.
    """
    if not has_company_permission(
        request.user,
        request.company,
        permission,
    ):
        raise PermissionDenied(
            "You do not have permission to perform this action."
        )


# ============================================================
# PURCHASE PERMISSIONS FOR TEMPLATES
# ============================================================

def _purchase_permissions(request):
    """
    Return purchase permissions for template/UI visibility.

    These flags control what the user sees.
    Protected views and actions must still enforce
    permissions using require_purchase_permission().
    """

    permission_map = {

        # ----------------------------------------------------
        # PURCHASE ORDER ACCESS
        # ----------------------------------------------------

        "can_view": "purchases.view_purchaseorder",
        "can_create": "purchases.add_purchaseorder",
        "can_edit": "purchases.change_purchaseorder",
        "can_delete": "purchases.delete_purchaseorder",

        # ----------------------------------------------------
        # PRODUCT ACCESS
        # ----------------------------------------------------

        "can_view_product": "inventory.view_product",

        # ----------------------------------------------------
        # PURCHASE ORDER WORKFLOW
        # ----------------------------------------------------

        "can_send": "purchases.can_send_purchase_order",
        "can_confirm": "purchases.can_confirm_purchase_order",
        "can_approve": "purchases.can_approve_purchase_order",
        "can_cancel": "purchases.can_cancel_purchase_order",
        "can_lock": "purchases.can_lock_purchase_order",

        # ----------------------------------------------------
        # PURCHASE ORDER EDITING
        # ----------------------------------------------------

        "can_change_vendor": "purchases.can_change_purchase_vendor",
        "can_change_price": "purchases.can_change_purchase_price",
        "can_apply_discount": "purchases.can_apply_purchase_discount",

        # ----------------------------------------------------
        # BUYER ASSIGNMENT
        # ----------------------------------------------------

        "can_assign_buyer": "purchases.can_assign_purchase_buyer",

        # ----------------------------------------------------
        # FINANCIAL VISIBILITY
        # ----------------------------------------------------

        "can_view_cost": "purchases.can_view_purchase_cost",
        "can_view_invoice": "purchases.can_view_purchase_invoice",
        "can_view_payment": "purchases.can_view_purchase_payment",
        "can_view_profit": "purchases.can_view_purchase_profit",
    }

    return {
        key: has_company_permission(
            request.user,
            request.company,
            permission,
        )
        for key, permission in permission_map.items()
    }
