import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import render, get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from core.utils import htmx_error, htmx_success
from core.utils.format_errors import _format_form_errors
from core.utils.module import _render

from inventory.forms.stocklocation_form import StockLocationForm
from inventory.models import StockLocation
from inventory.utils.permissions import (
    require_inventory_permission,
    _inventory_permissions,
)


logger = logging.getLogger(__name__)

MODULE = "inventory"


# ==========================================================
# LOCATIONS LIST
# ==========================================================

@login_required
@require_GET
def locations_list(request):

    require_inventory_permission(
        request,
        "inventory.view_stocklocation",
    )

    locations = (
        StockLocation.objects
        .filter(company=request.company)
        .order_by("name")
    )

    paginator = Paginator(locations, 10)

    paged_locations = paginator.get_page(
        request.GET.get("page")
    )

    context = {
        "locations": paged_locations,
        "permissions": _inventory_permissions(request),
    }

    template = (
        "inventory/warehouse/partials/locations_list_partial.html"
        if request.headers.get("HX-Request")
        else "inventory/warehouse/locations_list.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


# ==========================================================
# CREATE LOCATION FORM
# ==========================================================

@login_required
@require_GET
def get_empty_location_form(request):
    """
    Renders a blank StockLocationForm for the active company.
    """

    require_inventory_permission(
        request,
        "inventory.add_stocklocation",
    )

    form = StockLocationForm(
        company=request.company,
    )

    context = {
        "form": form,
        "back_url": reverse("inventory:locations_list"),
        "back_label": "Locations",
        "target": "#inventory-display",
        "permissions": _inventory_permissions(request),
    }

    template = (
        "inventory/warehouse/partials/location_form_partial.html"
        if request.headers.get("HX-Request")
        else "inventory/warehouse/location_form.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


# ==========================================================
# LOCATION DETAIL
# ==========================================================

@login_required
@require_GET
def location_detail(request, location_id):

    require_inventory_permission(
        request,
        "inventory.view_stocklocation",
    )

    location = get_object_or_404(
        StockLocation,
        pk=location_id,
        company=request.company,
    )

    form = StockLocationForm(
        company=request.company,
        instance=location,
    )

    context = {
        "location": location,
        "form": form,
        "back_url": reverse("inventory:locations_list"),
        "back_label": "Locations",
        "target": "#inventory-display",
        "permissions": _inventory_permissions(request),
    }

    template = (
        "inventory/warehouse/partials/location_form_partial.html"
        if request.headers.get("HX-Request")
        else "inventory/warehouse/location_form.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


# ==========================================================
# CREATE LOCATION
# ==========================================================

@login_required
@require_POST
def create_location(request):

    require_inventory_permission(
        request,
        "inventory.add_stocklocation",
    )

    company = request.company

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
        )

    form = StockLocationForm(
        data=request.POST,
        company=company,
    )

    if not form.is_valid():
        errors = _format_form_errors(form)

        return htmx_error(
            request,
            errors,
            trigger={
                "LocationValidationError": {
                    "errors": errors,
                }
            },
        )

    try:
        with transaction.atomic():

            location = form.save(commit=False)
            location.company = company
            location.save()

            # Save many-to-many fields if the form has any.
            form.save_m2m()

    except ValidationError as e:

        errors = (
            e.message_dict
            if hasattr(e, "message_dict")
            else {"__all__": e.messages}
        )

        return htmx_error(
            request,
            errors,
            trigger={
                "LocationValidationError": {
                    "errors": errors,
                }
            },
        )

    except Exception:

        logger.exception(
            "Unexpected error while creating stock location."
        )

        return htmx_error(
            request,
            "Failed to create location due to an internal server error.",
        )

    return htmx_success(
        request,
        "Location created successfully.",
        trigger={
            "LocationCreated": {
                "message": "Location created successfully.",
            }
        },
    )


# ==========================================================
# EDIT LOCATION
# ==========================================================

@login_required
@require_POST
def edit_location(request, location_id):

    require_inventory_permission(
        request,
        "inventory.change_stocklocation",
    )

    company = request.company

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
            trigger={
                "LocationFailed": {
                    "message": "User has no company assigned.",
                }
            },
        )

    try:
        with transaction.atomic():

            location = get_object_or_404(
                StockLocation.objects.select_for_update(),
                pk=location_id,
                company=company,
            )

            form = StockLocationForm(
                data=request.POST,
                company=company,
                instance=location,
            )

            if not form.is_valid():

                errors = _format_form_errors(form)

                return htmx_error(
                    request,
                    errors,
                    trigger={
                        "LocationValidationError": {
                            "errors": errors,
                        }
                    },
                )

            form.save()

    except ValidationError as e:

        errors = (
            e.message_dict
            if hasattr(e, "message_dict")
            else {"__all__": e.messages}
        )

        return htmx_error(
            request,
            errors,
            trigger={
                "LocationValidationError": {
                    "errors": errors,
                }
            },
        )

    except Exception:

        logger.exception(
            "Unexpected error occurred while updating location %s.",
            location_id,
        )

        return htmx_error(
            request,
            "Failed to save location due to an internal server error.",
            trigger={
                "LocationFailed": {
                    "message": (
                        "Failed to save location due to an internal error."
                    ),
                }
            },
        )

    return htmx_success(
        request,
        "Location updated successfully.",
        trigger={
            "LocationUpdated": {
                "message": "Location updated successfully.",
            }
        },
    )