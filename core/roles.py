from sales.roles import SALES_ROLE_PERMISSIONS
from purchases.roles import PURCHASE_ROLE_PERMISSIONS
from inventory.roles import INVENTORY_ROLE_PERMISSIONS
from accounting.roles import ACCOUNTING_ROLE_PERMISSIONS

# ============================================================
# USERS / COMPANY ACCOUNT ADMINISTRATION
# ============================================================

# Can view users, create accounts, and add users to the active company.
COMPANY_ACCOUNT_CREATOR_PERMS = [
    "users.view_user",
    "users.add_user",
    "users.can_manage_company_members",
]

# Can view and edit existing user accounts within the active company.
COMPANY_ACCOUNT_EDITOR_PERMS = [
    "users.view_user",
    "users.change_user",
    "users.can_manage_company_members",
]

# Can create and edit user accounts within the active company.
COMPANY_ACCOUNT_MANAGER_PERMS = list(dict.fromkeys(
    COMPANY_ACCOUNT_CREATOR_PERMS + COMPANY_ACCOUNT_EDITOR_PERMS
))

# Full administration of users and company memberships.
USER_ADMIN_PERMS = list(dict.fromkeys(
    COMPANY_ACCOUNT_MANAGER_PERMS + [
        "users.can_assign_company_roles",
        "users.can_deactivate_company_members",
    ]
))


# ============================================================
# CORE / COMPANY ADMINISTRATION
# ============================================================

CORE_VIEWER_PERMS = [
    "core.view_company",
    "core.view_companycurrency",
    "core.view_partner",
]



CORE_ADMIN_PERMS = CORE_VIEWER_PERMS + [
    "core.add_company",
    "core.change_company",

    "core.add_companycurrency",
    "core.change_companycurrency",
    "core.delete_companycurrency",

    "core.view_partner",
    "core.add_partner",
    "core.change_partner",
    "core.delete_partner",
]



# ============================================================
# CENTRAL ROLE REGISTRY
# ============================================================


# ============================================================
# CENTRAL ROLE REGISTRY
# ============================================================

ROLE_PERMISSIONS = {
    # Sales
    **SALES_ROLE_PERMISSIONS,

    # Purchases
    **PURCHASE_ROLE_PERMISSIONS,

    # Inventory
    **INVENTORY_ROLE_PERMISSIONS,

    # Accounting
    **ACCOUNTING_ROLE_PERMISSIONS,

    # Users / Company Administration
    "Company Account Creator": COMPANY_ACCOUNT_CREATOR_PERMS,
    "Company Account Editor": COMPANY_ACCOUNT_EDITOR_PERMS,
    "Company Account Manager": COMPANY_ACCOUNT_MANAGER_PERMS,
    "User Administrator": USER_ADMIN_PERMS,

    # Core / Company Administration
    "Core Viewer": CORE_VIEWER_PERMS,
    "Company Administrator": CORE_ADMIN_PERMS,
}
