
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from core.utils import htmx_error, htmx_success
from core.utils.format_errors import _format_form_errors
from core.utils.module import _render

from inventory.forms.warehouse_form import WarehouseForm
from inventory.models import Warehouse
from inventory.utils.permissions import (
    require_inventory_permission,
    _inventory_permissions,
)


logger = logging.getLogger(__name__)

MODULE = "inventory"


@login_required
@require_GET
def warehouse_list(request):
    require_inventory_permission(request, "inventory.view_warehouse")

    warehouses = (
        Warehouse.objects.filter(
            active=True,
            company=request.company,
        )
        .annotate(
            locations_count=Count(
                "locations",
                filter=Q(
                    locations__active=True,
                    locations__company=request.company,
                ),
                distinct=True,
            )
        )
        .order_by("name")
    )

    context = {
        "warehouses": warehouses,
        "permissions": _inventory_permissions(request),
    }

    template = (
        "inventory/warehouse/partials/warehouse_list_partial.html"
        if request.headers.get("HX-Request")
        else "inventory/warehouse/warehouse_list.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
@require_GET
def get_empty_warehouse_form(request):
    """Render a blank WarehouseForm for the active company."""

    require_inventory_permission(request, "inventory.add_warehouse")

    form = WarehouseForm(company=request.company)

    context = {
        "form": form,
        "back_url": reverse("inventory:warehouse_list"),
        "back_label": "Warehouses",
        "permissions": _inventory_permissions(request),
    }

    template = (
        "inventory/warehouse/partials/warehouse_form_partial.html"
        if request.headers.get("HX-Request")
        else "inventory/warehouse/warehouse_form.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
@require_GET
def warehouse_detail(request, warehouse_id):
    require_inventory_permission(request, "inventory.view_warehouse")

    warehouse = get_object_or_404(
        Warehouse.objects.filter(company=request.company),
        pk=warehouse_id,
    )

    form = WarehouseForm(
        company=request.company,
        instance=warehouse,
    )

    context = {
        "warehouse": warehouse,
        "form": form,
        "back_url": reverse("inventory:warehouse_list"),
        "back_label": "Warehouses",
        "permissions": _inventory_permissions(request),
    }

    template = (
        "inventory/warehouse/partials/warehouse_form_partial.html"
        if request.headers.get("HX-Request")
        else "inventory/warehouse/warehouse_form.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


@login_required
@require_POST
def edit_warehouse(request, warehouse_id):
    require_inventory_permission(request, "inventory.change_warehouse")

    company = request.company

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
            trigger={
                "WarehouseFailed": {
                    "message": "User has no company assigned."
                }
            },
        )

    try:
        with transaction.atomic():
            warehouse = get_object_or_404(
                Warehouse.objects.select_for_update().filter(
                    company=company,
                ),
                pk=warehouse_id,
            )

            form = WarehouseForm(
                data=request.POST,
                company=company,
                instance=warehouse,
            )

            if not form.is_valid():
                errors = _format_form_errors(form)

                return htmx_error(
                    request,
                    errors,
                    trigger={
                        "WarehouseValidationError": {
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
                "WarehouseValidationError": {
                    "errors": errors,
                }
            },
        )

    except Exception:
        logger.exception(
            "Unexpected error occurred during warehouse update. "
            "Warehouse ID: %s",
            warehouse_id,
        )

        return htmx_error(
            request,
            "Failed to save warehouse due to an internal server error.",
            trigger={
                "WarehouseFailed": {
                    "message": (
                        "Failed to save warehouse due to an internal error."
                    )
                }
            },
        )

    return htmx_success(
        request,
        "Warehouse updated successfully.",
    )


@login_required
@require_POST
def create_warehouse(request):
    require_inventory_permission(request, "inventory.add_warehouse")

    company = request.company

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
        )

    form = WarehouseForm(
        data=request.POST,
        company=company,
    )

    if not form.is_valid():
        return htmx_error(
            request,
            _format_form_errors(form),
        )

    try:
        with transaction.atomic():
            # WarehouseForm.save() is responsible for assigning the
            # active company and deriving the company partner.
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
        )

    except Exception:
        logger.exception(
            "Unexpected error while creating warehouse."
        )

        return htmx_error(
            request,
            "Failed to create warehouse due to an internal server error.",
        )

    return htmx_success(
        request,
        "Warehouse created successfully.",
    )
