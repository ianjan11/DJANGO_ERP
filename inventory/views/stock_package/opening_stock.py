import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls.base import reverse
from django.views.decorators.http import require_POST, require_GET
from django.db import transaction

from core.utils import htmx_error, htmx_success
from core.utils.company_roles import has_company_permission

from inventory.forms.opening_stock_form import OpeningStockFormSet
from inventory.services.opening_stock.opening_stock_service import OpeningStockService

logger = logging.getLogger(__name__)

PARTIAL = "inventory/stock/partials/opening_stock_partial.html"
PAGE = "inventory/stock/opening_stock.html"
ROW = "inventory/stock/partials/opening_stock_row.html"


def check_opening_stock_permission(request, company):
    if not company:
        raise Http404

    if not has_company_permission(
        request.user,
        company,
        "inventory.add_stockquant",
    ):
        raise PermissionDenied


@login_required
@require_GET
def opening_stock_view(request):
    company = request.company
    check_opening_stock_permission(request, company)

    formset = OpeningStockFormSet(
        prefix="items",
        company=company,
    )

    context = {
        "formset": formset,
    }

    template = (
        PARTIAL
        if request.headers.get("HX-Request")
        else PAGE
    )

    return render(request, template, context)


@login_required
@require_GET
def get_empty_form(request):
    company = request.company
    check_opening_stock_permission(request, company)

    prefix = request.GET.get("prefix", "items")

    try:
        total_forms = int(request.GET.get("total_forms", 0))
    except (ValueError, TypeError):
        return htmx_error(request, "Invalid form index.")

    if total_forms < 0 or total_forms >= 500:
        return htmx_error(request, "Maximum opening stock lines reached.")

    formset = OpeningStockFormSet(
        prefix=prefix,
        company=company,
    )

    form = formset.empty_form
    form.prefix = f"{prefix}-{total_forms}"

    html = render_to_string(
        ROW,
        {
            "form": form,
            "form_idx": total_forms + 1,
        },
        request=request,
    )

    return HttpResponse(html)


@login_required
@require_POST
def create_opening_stock(request):

    for key, value in request.POST.items():
        if key.startswith("items-"):
            print(key, value)

    company = request.company
    user = request.user

    check_opening_stock_permission(request, company)


    formset = OpeningStockFormSet(
        request.POST,
        prefix="items",
        company=company,
    )



    if not formset.is_valid():
        errors = []

        for index, form in enumerate(formset.forms, start=1):
            for field, messages in form.errors.items():
                for message in messages:
                    errors.append(
                        f"Line {index} - {field}: {message}\n"
                    )

        for message in formset.non_form_errors():
            errors.append(str(message))

        return htmx_error(request, errors)

    # Exclude rows marked for deletion.
    rows = [
        form.cleaned_data
        for form in formset.forms
        if form.cleaned_data
        and not form.cleaned_data.get("DELETE", False)
    ]

    if not rows:
        return htmx_error(
            request,
            "Enter at least one opening stock line.",
        )

    try:
        with transaction.atomic():
            result = OpeningStockService(company, user, rows).complete_opening_stock()

    except ValidationError as exc:
        return htmx_error(request, exc.messages)


    except PermissionDenied:
        raise

    except Exception:
        logger.exception(
            "Opening stock initialization failed for company %s",
            company.pk,
        )

        return htmx_error(
            request,
            "Unable to initialize opening stock. Please try again.",
        )

    return htmx_success(
        request,
        "Opening stock was successfully initialized.",
        redirect_url=reverse('inventory:physical_inventory'),
        target='#inventory_display'

    )


