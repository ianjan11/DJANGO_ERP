from django.core.exceptions import PermissionDenied
from core.utils.company_roles import has_company_permission


def require_accounting_permission(request, permission):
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


def _accounting_permissions(request):
    """
    Permissions exposed to templates.

    These values are for UI visibility only. Every protected view
    must perform its own server-side permission check as well.
    """

    permission_map = {
        # Viewing
        "can_view_account": "accounting.view_account",
        "can_view_journal": "accounting.view_journal",
        "can_view_move": "accounting.view_accountmove",
        "can_view_payment": "accounting.view_payment",

        # Account moves
        "can_create_move": "accounting.add_accountmove",
        "can_edit_move": "accounting.change_accountmove",
        "can_delete_move": "accounting.delete_accountmove",
        "can_post_move": "accounting.can_post_account_move",
        "can_change_move_date": "accounting.can_change_account_move_date",
        "can_reverse_move": "accounting.can_reverse_account_move",
        "can_cancel_move": "accounting.can_cancel_account_move",

        # Payments
        "can_create_payment": "accounting.add_payment",
        "can_edit_payment": "accounting.change_payment",
        "can_delete_payment": "accounting.delete_payment",
        "can_post_payment": "accounting.can_post_payment",

        # Reconciliation
        "can_reconcile": "accounting.can_reconcile_entries",
        "can_unreconcile": "accounting.can_unreconcile_entries",

        # Chart of accounts
        "can_create_account": "accounting.add_account",
        "can_edit_account": "accounting.change_account",

        # Journals
        "can_create_journal": "accounting.add_journal",
        "can_edit_journal": "accounting.change_journal",

        # Currencies
        "can_view_currency": "core.view_companycurrency",
        "can_change_currency": "core.change_companycurrency",

    }

    return {
        key: has_company_permission(
            request.user,
            request.company,
            permission,
        )
        for key, permission in permission_map.items()
    }