
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.views.decorators.http import require_GET

from core.forms.company_form import CompanyForm
from core.utils.permissions import require_core_permission, _core_permissions


logger = logging.getLogger("core.settings")

MODULE = "settings"

TEMPLATE = "core/settings/settings.html"


@login_required
@require_GET
def settings_view(request):
    company = getattr(request, "company", None)

    if not company:
        raise PermissionDenied(
            "No active company is selected."
        )

    require_core_permission(
        request,
        "core.change_company",
    )

    company_form = CompanyForm(
        instance=company,
        user=request.user,
    )

    context = {
        "company": company,
        "company_form": company_form,
        "permissions": _core_permissions(request),
        "default_module": MODULE,
    }

    return render(
        request,
        TEMPLATE,
        context,
    )
