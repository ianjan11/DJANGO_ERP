
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from core.utils import htmx_error, htmx_success
from core.utils.company_roles import has_company_permission
from core.utils.format_errors import _format_form_errors

from inventory.forms.product_form import ProductForm
from inventory.models import StockLocation, Warehouse
from inventory.services.stock.load_product import load_product
from inventory.services.stock.product_accounts import (
    populate_product_accounts,
)
from inventory.services.cost_and_valuation.change_product_cost import (
    change_product_cost,
)
from inventory.services.cost_and_valuation.costing_method import (
    change_costing_method,
)
from inventory.utils.permissions import (
    require_inventory_permission,
)


logger = logging.getLogger("sales_invoice")


# ---------------------------------------------------------------------------
# TEMPLATE PERMISSIONS
# ---------------------------------------------------------------------------

def _product_permissions(request):
    """
    Permissions exposed to templates.

    These flags control UI visibility only. Protected operations
    must still check permissions inside their respective views.
    """
    company = request.company
    user = request.user

    return {
        "can_view_product": has_company_permission(
            user, company, "inventory.view_product"
        ),
        "can_create_product": has_company_permission(
            user, company, "inventory.add_product"
        ),
        "can_edit_product": has_company_permission(
            user, company, "inventory.change_product"
        ),
        "can_view_warehouse": has_company_permission(
            user, company, "inventory.view_warehouse"
        ),
        "can_view_location": has_company_permission(
            user, company, "inventory.view_stocklocation"
        ),
        "can_view_product_cost": has_company_permission(
            user, company, "inventory.can_view_product_cost"
        ),
        "can_change_product_cost": has_company_permission(
            user, company, "inventory.can_change_product_cost"
        ),
        "can_change_costing_method": has_company_permission(
            user, company, "inventory.can_change_costing_method"
        ),
    }


def _restrict_product_form(form, permissions):
    """
    Remove sensitive form fields when the user does not have
    permission to manage the corresponding values.
    """
    if not permissions["can_change_product_cost"]:
        form.fields.pop("product_cost", None)

    if not permissions["can_change_costing_method"]:
        form.fields.pop("costing_method", None)

    return form


# ---------------------------------------------------------------------------
# PRODUCT DETAIL
# ---------------------------------------------------------------------------

@login_required
@require_GET
def product_detail_view(request, product_id):
    require_inventory_permission(
        request,
        "inventory.view_product",
    )

    product = load_product(
        product_id,
        request,
    )

    permissions = _product_permissions(request)

    # Only expose warehouse and location dropdown data to users
    # who have permission to view those resources.
    warehouses = (
        Warehouse.objects.filter(company=request.company)
        if permissions["can_view_warehouse"]
        else Warehouse.objects.none()
    )

    all_locations = (
        StockLocation.objects.filter(company=request.company)
        if permissions["can_view_location"]
        else StockLocation.objects.none()
    )

    form = ProductForm(
        company=request.company,
        instance=product,
    )

    _restrict_product_form(form, permissions)

    context = {
        "product": product,
        "warehouses": warehouses,
        "all_locations": all_locations,
        "form": form,
        "permissions": permissions,
        "back_url": reverse("inventory:view_stock"),
        "back_label": " Products ",
        "target": "#inventory-display",
    }

    if request.headers.get("HX-Request"):
        return render(
            request,
            "inventory/stock/partials/product_form.html",
            context,
        )

    return render(
        request,
        "inventory/stock/stock_details.html",
        context,
    )


# ---------------------------------------------------------------------------
# EMPTY PRODUCT FORM
# ---------------------------------------------------------------------------

@login_required
@require_GET
def get_empty_product_form(request):
    require_inventory_permission(
        request,
        "inventory.add_product",
    )

    permissions = _product_permissions(request)

    form = ProductForm(
        company=request.company,
    )

    _restrict_product_form(form, permissions)

    context = {
        "form": form,
        "product": None,
        "permissions": permissions,
        "back_url": reverse("inventory:view_stock"),
        "back_label": " Products ",
        "target": "#inventory-display",
    }

    if request.headers.get("HX-Request"):
        return render(
            request,
            "inventory/stock/partials/product_form.html",
            context,
        )

    return render(
        request,
        "inventory/stock/stock_details.html",
        context,
    )

# ---------------------------------------------------------------------------
# CREATE PRODUCT
# ---------------------------------------------------------------------------

@login_required
@require_POST
def create_product_view(request):
    require_inventory_permission(
        request,
        "inventory.add_product",
    )

    permissions = _product_permissions(request)

    form = ProductForm(
        request.POST,
        company=request.company,
    )

    _restrict_product_form(form, permissions)

    if not form.is_valid():
        return htmx_error(
            request,
            _format_form_errors(form),
        )

    opening_cost = form.cleaned_data.get("product_cost")

    # Opening cost is a sensitive valuation operation.
    if opening_cost is not None:
        require_inventory_permission(
            request,
            "inventory.can_change_product_cost",
        )

    try:
        with transaction.atomic():
            product = form.save(commit=False)

            # Company assignment is authoritative.
            product.company = request.company

            populate_product_accounts(product)

            product.save()
            form.save_m2m()

            # Initial cost is handled by the valuation service.
            # Do not write directly to the product cost field.
            if opening_cost is not None and product.is_stockable:
                change_product_cost(
                    product.pk,
                    opening_cost,
                    "Initial cost",
                    user=request.user,
                )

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
            "Unexpected error while creating product"
        )

        return htmx_error(
            request,
            "Failed to create product due to an internal server error.",
        )

    return htmx_success(
        request,
        message="Successfully created product.",
        redirect_url=reverse(
            "inventory:stock_detail",
            args=[product.pk],
        ),
        target="#inventory-display",
        trigger={
            "paymentCreated": {
                "message": "User has no company assigned."
            }
        },
    )


# ---------------------------------------------------------------------------
# EDIT PRODUCT
# ---------------------------------------------------------------------------

@login_required
@require_POST
def edit_product_view(request, product_id):
    require_inventory_permission(
        request,
        "inventory.change_product",
    )

    company = request.company
    permissions = _product_permissions(request)

    message = "Product updated successfully."

    try:
        with transaction.atomic():
            product = load_product(
                product_id,
                request,
                for_update=True,
            )

            old_method = product.costing_method

            form = ProductForm(
                request.POST,
                instance=product,
                company=company,
            )



            _restrict_product_form(form, permissions)

            if not form.is_valid():
                errors = _format_form_errors(form)

                return htmx_error(
                    request,
                    errors,
                    trigger={
                        "ProductValidationError": {
                            "errors": errors,
                        }
                    },
                )

            # The form may not expose costing_method to users
            # without the dedicated costing permission.
            new_method = form.cleaned_data.get(
                "costing_method",
                old_method,
            )

            # Save ordinary product fields first.
            # The form does not directly change costing_method.
            form.save()

            if new_method != old_method:
                require_inventory_permission(
                    request,
                    "inventory.can_change_costing_method",
                )

                # This service validates stock and valuation-layer
                # consistency. Any failure rolls back the whole edit.
                change_costing_method(
                    product.pk,
                    new_method,
                    user=request.user,
                )

                message = (
                    f"Product updated. Costing method changed "
                    f"from {old_method} to {new_method}."
                )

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
                "ProductValidationError": {
                    "errors": errors,
                }
            },
        )

    except Exception:
        logger.exception(
            "Unexpected error occurred during product update"
        )

        return htmx_error(
            request,
            "Failed to save product due to an internal server error.",
            trigger={
                "productFailed": {
                    "message": (
                        "Failed to save product due to an internal error."
                    )
                }
            },
        )

    return htmx_success(
        request,
        message,
        trigger={
            "ProductSuccess": {
                "message": message,
            }
        },
        target="#inventory-display",
    )





# ---------------------------------------------------------------------------
# DELETE PRODUCT
# ---------------------------------------------------------------------------

from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.core.exceptions import ValidationError


@login_required
@require_POST
def delete_product_view(request):
    require_inventory_permission(
        request,
        "inventory.change_product",
    )

    message = "Products deleted successfully."

    try:
        with transaction.atomic():

            raw_ids = list(dict.fromkeys(
                request.POST.getlist("ids")
            ))

            if not raw_ids:
                return htmx_error(
                    request,
                    "Select at least one product to delete.",
                )


            # Resolve and lock all selected products first.
            products = [
                load_product(
                    p_id,
                    request,
                    for_update=True,
                )
                for p_id in raw_ids
            ]

            # Delete individually to preserve model delete behaviour.
            for product in products:
                product.delete()

    except ProtectedError:
        return htmx_error(
            request,
            "One or more products cannot be deleted because they are referenced by existing records.",
        )

    except ValidationError as e:
        errors = (
            e.message_dict
            if hasattr(e, "message_dict")
            else {"__all__": e.messages}
        )

        return htmx_error(request, errors)

    except Exception:
        logger.exception(
            "Unexpected error occurred during product deletion"
        )

        return htmx_error(
            request,
            "Failed to delete products due to an internal server error.",
        )

    return htmx_success(
        request,
        message,
        redirect_url=reverse("inventory:view_stock"),
        target="#inventory-display",

    )




