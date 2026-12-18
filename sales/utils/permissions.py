from django.core.exceptions import PermissionDenied
from core.utils.company_roles import has_company_permission


def require_sales_permission(request, permission):
    """
    Check permission against the active company membership.
    """
    if not has_company_permission(
        request.user,
        request.company,
        permission,
    ):
        raise PermissionDenied(
            "You do not have permission to perform this action."
        )



def _sales_permissions(request):
    """
    Permissions exposed to templates.
    These values are for UI visibility only. Every protected view below
    performs its own server-side permission check as well.
    """
    from core.utils.company_roles import has_company_permission

    permission_map = {
        "can_view": "sales.view_salesorder",
        "can_create": "sales.add_salesorder",
        "can_edit": "sales.change_salesorder",
        "can_confirm": "sales.can_confirm_sale",
        "can_delete": "sales.delete_salesorder",
        "can_cancel": "sales.can_cancel_sale",
        "can_view_delivery": "sales.can_view_sale_delivery",
        "can_view_invoice": "sales.can_view_sale_invoice",
        "can_override_price": "sales.can_override_price",
        "can_view_cost": "sales.can_view_sale_cost",
        "can_view_profit": "sales.can_view_sale_profit",
        "can_view_all": "sales.can_view_all_sales_orders",
    }

    return {
        key: has_company_permission(
            request.user,
            request.company,
            permission,
        )
        for key, permission in permission_map.items()
    }
