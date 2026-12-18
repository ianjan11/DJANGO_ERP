
from django.core.exceptions import PermissionDenied

from core.utils.company_roles import has_company_permission


def require_inventory_permission(request, permission):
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


def _inventory_permissions(request):
    """
    Permissions exposed to inventory templates.

    These values control UI visibility only.
    Protected views and service actions must perform
    their own server-side permission checks.
    """

    permission_map = {
        # GENERAL VISIBILITY
        "can_view": "inventory.view_stockpicking",
        "can_view_products": "inventory.view_product",
        "can_view_categories": "inventory.view_productscategory",
        "can_view_warehouses": "inventory.view_warehouse",
        "can_view_locations": "inventory.view_stocklocation",
        "can_view_pickings": "inventory.view_stockpicking",
        "can_view_moves": "inventory.view_stockmove",

        # PRODUCT MANAGEMENT
        "can_create_product": "inventory.add_product",
        "can_edit_product": "inventory.change_product",
        "can_delete_product": "inventory.delete_product",

        # CATEGORY MANAGEMENT
        "can_create_category": "inventory.add_productscategory",
        "can_edit_category": "inventory.change_productscategory",
        "can_delete_category": "inventory.delete_productscategory",
        "can_manage_category_valuation": (
            "inventory.can_manage_category_valuation"
        ),

        # WAREHOUSE MANAGEMENT
        "can_create_warehouse": "inventory.add_warehouse",
        "can_edit_warehouse": "inventory.change_warehouse",
        "can_delete_warehouse": "inventory.delete_warehouse",

        # LOCATION MANAGEMENT
        "can_create_location": "inventory.add_stocklocation",
        "can_edit_location": "inventory.change_stocklocation",
        "can_delete_location": "inventory.delete_stocklocation",
        "can_adjust_stock": "inventory.can_adjust_location_stock",

        # PICKING OPERATIONS
        "can_create_picking": "inventory.add_stockpicking",
        "can_edit_picking": "inventory.change_stockpicking",
        "can_confirm_picking": "inventory.can_confirm_stock_picking",
        "can_assign_picking": "inventory.can_assign_stock_picking",
        "can_validate_picking": "inventory.can_validate_stock_picking",
        "can_cancel_picking": "inventory.can_cancel_stock_picking",

        # BACKORDERS AND RETURNS
        "can_create_backorder": "inventory.change_stockpicking",
        "can_cancel_backorder": "inventory.change_stockpicking",
        "can_create_stock_return": "inventory.change_stockpicking",

        # STOCK MOVE OPERATIONS
        "can_confirm_move": "inventory.can_confirm_stock_move",
        "can_assign_move": "inventory.can_assign_stock_move",
        "can_unreserve_move": "inventory.can_unreserve_stock_move",
        "can_complete_move": "inventory.can_complete_stock_move",
        "can_cancel_move": "inventory.can_cancel_stock_move",

        # COST AND VALUATION
        "can_view_product_cost": "inventory.can_view_product_cost",
        "can_change_product_cost": "inventory.can_change_product_cost",
        "can_change_costing_method": "inventory.can_change_costing_method",
        "can_view_valuation": "inventory.can_view_warehouse_valuation",

        "can_change_stock_quant": "inventory.change_stockquant",
        "can_add_stock_quant": "inventory.add_stockquant",
        "can_delete_stock_quant": "inventory.delete_stockquant",

    }

    return {
        key: has_company_permission(
            request.user,
            request.company,
            permission,
        )
        for key, permission in permission_map.items()
    }
