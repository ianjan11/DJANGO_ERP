
# ============================================================
# SALES ROLES AND PERMISSIONS
# ============================================================


# ============================================================
# SALES VIEWER
# ============================================================

SALES_VIEWER_PERMS = [
    "sales.view_salesorder",
    "sales.can_view_sale_delivery",
    "sales.can_view_sale_invoice",
    "inventory.view_product",
    "core.view_partner",
]


# ============================================================
# SALES CASHIER
# ============================================================

SALES_CASHIER_PERMS = [
    "sales.view_salesorder",
    "sales.add_salesorder",
    "sales.change_salesorder",
    "sales.can_confirm_sale",
    "inventory.view_product",
    "core.view_partner",

]


# ============================================================
# SALES REPRESENTATIVE
# ============================================================

SALES_REP_PERMS = SALES_CASHIER_PERMS + [
    "sales.can_view_sale_delivery",
    "sales.can_view_sale_invoice",

]


# ============================================================
# SALES MANAGER
# ============================================================

SALES_MANAGER_PERMS = SALES_REP_PERMS + [
    "sales.delete_salesorder",
    "sales.can_override_price",
    "sales.can_cancel_sale",
    "sales.can_lock_sale",
    "sales.can_view_sale_cost",
    "sales.can_view_sale_profit",
    "sales.can_view_all_sales_orders",
]


# ============================================================
# SALES ROLE REGISTRY
# ============================================================

SALES_ROLE_PERMISSIONS = {
    "Sales Viewer": SALES_VIEWER_PERMS,
    "Sales Cashier": SALES_CASHIER_PERMS,
    "Sales Representative": SALES_REP_PERMS,
    "Sales Manager": SALES_MANAGER_PERMS,
}
