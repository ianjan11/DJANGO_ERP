
# ============================================================
# INVENTORY VIEWER
# ============================================================

INVENTORY_VIEWER_PERMS = [
    # Products
    "inventory.view_product",
    "inventory.view_productscategory",

    # Warehouse structure
    "inventory.view_warehouse",
    "inventory.view_stocklocation",

    # Stock operations
    "inventory.view_stockpicking",
    "inventory.view_stockmove",
]


# ============================================================
# STOCK CLERK
# ============================================================

STOCK_CLERK_PERMS = INVENTORY_VIEWER_PERMS + [
    # Picking operations
    "inventory.add_stockpicking",
    "inventory.change_stockpicking",
    "inventory.can_confirm_stock_picking",
    "inventory.can_assign_stock_picking",
    "inventory.can_validate_stock_picking",

    # Stock move operations
    "inventory.can_confirm_stock_move",
    "inventory.can_assign_stock_move",
    "inventory.can_complete_stock_move",
]


# ============================================================
# INVENTORY OFFICER
# ============================================================

INVENTORY_OFFICER_PERMS = STOCK_CLERK_PERMS + [
    # Stock move management
    "inventory.can_unreserve_stock_move",

    # Product management
    "inventory.add_product",
    "inventory.change_product",

    # Category management
    "inventory.add_productscategory",
    "inventory.change_productscategory",
    "inventory.can_manage_category_valuation",
]


# ============================================================
# INVENTORY MANAGER
# ============================================================

INVENTORY_MANAGER_PERMS = INVENTORY_OFFICER_PERMS + [
    # Picking administration
    "inventory.can_cancel_stock_picking",

    # Stock move administration
    "inventory.can_cancel_stock_move",

    # Product administration
    "inventory.delete_product",
    "inventory.change_stockquant",
    "inventory.add_stockquant",
    "inventory.delete_stockquant",

    # Category administration
    "inventory.delete_productscategory",

    # Warehouse administration
    "inventory.add_warehouse",
    "inventory.change_warehouse",
    "inventory.delete_warehouse",

    # Location administration
    "inventory.add_stocklocation",
    "inventory.change_stocklocation",
    "inventory.delete_stocklocation",

    # Stock valuation
    "inventory.can_view_warehouse_valuation",
    "inventory.can_adjust_location_stock",

    # Product costing
    "inventory.can_view_product_cost",
    "inventory.can_change_product_cost",
    "inventory.can_change_costing_method",

    # data exchange: field-level
    "inventory.export_pricing",
    "inventory.export_costing",
    "inventory.export_taxes",
    "inventory.import_pricing",
    "inventory.import_costing",
    "inventory.import_taxes",

]


# ============================================================
# INVENTORY ROLE REGISTRY
# ============================================================

INVENTORY_ROLE_PERMISSIONS = {
    "Inventory Viewer": INVENTORY_VIEWER_PERMS,
    "Stock Clerk": STOCK_CLERK_PERMS,
    "Inventory Officer": INVENTORY_OFFICER_PERMS,
    "Inventory Manager": INVENTORY_MANAGER_PERMS,
}
