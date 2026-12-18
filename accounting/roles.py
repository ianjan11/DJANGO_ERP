
# ============================================================
# ACCOUNTING ROLES AND PERMISSIONS
# ============================================================


# ============================================================
# ACCOUNTING VIEWER
# ============================================================

ACCOUNTING_VIEWER_PERMS = [
    # Chart of accounts
    "accounting.view_account",

    # Journals
    "accounting.view_journal",

    # Accounting documents
    "accounting.view_accountmove",

    # Payments
    "accounting.view_payment",

    # Taxes
    "accounting.view_tax",

    # Company currencies
    "core.view_companycurrency",
]


# ============================================================
# BILLING CLERK
# ============================================================

BILLING_CLERK_PERMS = ACCOUNTING_VIEWER_PERMS + [
    # Accounting document creation and editing
    "accounting.add_accountmove",
    "accounting.change_accountmove",

    # Payment registration and editing
    "accounting.add_payment",
    "accounting.change_payment",
    "accounting.can_post_payment",
]


# ============================================================
# ACCOUNTANT
# ============================================================

ACCOUNTANT_PERMS = BILLING_CLERK_PERMS + [
    # Journal entry operations
    "accounting.can_post_account_move",
    "accounting.can_change_account_move_date",
    "accounting.can_reverse_account_move",

    # Reconciliation
    "accounting.can_reconcile_entries",
]


# ============================================================
# ACCOUNTING MANAGER
# ============================================================

ACCOUNTING_MANAGER_PERMS = ACCOUNTANT_PERMS + [
    # Draft document deletion
    "accounting.delete_accountmove",
    "accounting.delete_payment",

    # Chart of accounts management
    "accounting.add_account",
    "accounting.change_account",
    "accounting.delete_account",

    # Journal management
    "accounting.add_journal",
    "accounting.change_journal",

    # Tax management
    "accounting.add_tax",
    "accounting.change_tax",
    "accounting.delete_tax",

    # Company currency management
    "core.add_companycurrency",
    "core.change_companycurrency",

    # Advanced accounting operations
    "accounting.can_unreconcile_entries",
    "accounting.can_cancel_account_move",


]


# ============================================================
# ACCOUNTING ROLE REGISTRY
# ============================================================

ACCOUNTING_ROLE_PERMISSIONS = {
    "Accounting Viewer": ACCOUNTING_VIEWER_PERMS,
    "Billing Clerk": BILLING_CLERK_PERMS,
    "Accountant": ACCOUNTANT_PERMS,
    "Accounting Manager": ACCOUNTING_MANAGER_PERMS,
}
