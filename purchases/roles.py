
# ============================================================
# PURCHASE ROLES AND PERMISSIONS
# ============================================================


# ============================================================
# PURCHASE VIEWER
# ============================================================

PURCHASE_VIEWER_PERMS = [
    "purchases.view_purchaseorder",
    "purchases.can_view_purchase_cost",
    "purchases.can_view_purchase_invoice",
    "inventory.view_product",
    "core.view_partner",

]


# ============================================================
# PURCHASE CLERK
# ============================================================

PURCHASE_CLERK_PERMS = [
    "purchases.view_purchaseorder",
    "purchases.add_purchaseorder",
    "purchases.change_purchaseorder",
    "purchases.can_send_purchase_order",
    "inventory.view_product",
    "core.view_partner",

]


# ============================================================
# PURCHASE OFFICER
# ============================================================

PURCHASE_OFFICER_PERMS = PURCHASE_CLERK_PERMS + [
    "purchases.can_confirm_purchase_order",
    "purchases.can_change_purchase_vendor",
    "purchases.can_change_purchase_price",
    "purchases.can_apply_purchase_discount",
    "purchases.can_view_purchase_cost",
    "purchases.can_view_purchase_invoice",


]


# ============================================================
# PURCHASE MANAGER
# ============================================================

PURCHASE_MANAGER_PERMS = PURCHASE_OFFICER_PERMS + [
    "purchases.delete_purchaseorder",
    "purchases.can_approve_purchase_order",
    "purchases.can_assign_purchase_buyer",
    "purchases.can_cancel_purchase_order",
    "purchases.can_lock_purchase_order",
    "purchases.can_view_purchase_payment",
    "purchases.can_view_purchase_profit",
]


# ============================================================
# PURCHASE ROLE REGISTRY
# ============================================================

PURCHASE_ROLE_PERMISSIONS = {
    "Purchase Viewer": PURCHASE_VIEWER_PERMS,
    "Purchase Clerk": PURCHASE_CLERK_PERMS,
    "Purchase Officer": PURCHASE_OFFICER_PERMS,
    "Purchase Manager": PURCHASE_MANAGER_PERMS,
}
