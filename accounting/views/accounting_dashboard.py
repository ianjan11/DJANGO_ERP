
from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from accounting.utils.permissions import require_accounting_permission


@login_required
def accounting_dashboard(request):

    require_accounting_permission(
        request,
        "accounting.view_accountmove",
    )

    if request.headers.get("HX-Request"):
        return render(
            request,
            "accounting/partials/dashboard_content.html",
        )

    return render(
        request,
        "accounting/accounting_dashboard.html",
    )
