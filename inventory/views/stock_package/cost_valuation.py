import logging
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, render
from django.urls.base import reverse
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET, require_POST
from core.utils import htmx_error, htmx_success
from core.utils.format_errors import _format_form_errors
from inventory.forms import ProductPriceForm
from inventory.forms.stock_revaluation_form import StockRevaluationForm
from inventory.models import Product, ProductPrice
from inventory.services.stock.load_product import load_product
from inventory.services.cost_and_valuation.change_product_cost import (
    change_product_cost,
)
from inventory.utils.permissions import require_inventory_permission
from django.utils import timezone


logger = logging.getLogger("sales.invoice")

PARTIAL = "inventory/stock/partials/revalue_cost_partial.html"
PAGE = "inventory/stock/revalue_cost.html"

# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------
def _context(product, form, include_valuation=False):
    """
    Build product pricing context.

    Cost history and valuation layers are only included for users who have
    explicitly passed the product-cost viewing permission check.
    """

    price_form = ProductPriceForm(product=product)


    context = {
        "product": product,
        "form": form,
        "prices": product.prices.all().order_by("start_date")[:25],
        "back_url": reverse(
            "inventory:stock_detail",
            args=[product.id],
        ),

        "price_form" : price_form,
    }


    if include_valuation:
        context.update({
            "cost_history": (
                product.cost_history
                .select_related("created_by")[:25]
            ),
            "open_layers": (
                product.valuation_layers
                .filter(remaining_quantity__gt=0)[:25]
            ),
        })

    return context


def _validation_errors(error):
    return (
        error.message_dict
        if hasattr(error, "message_dict")
        else {"__all__": error.messages}
    )
# ---------------------------------------------------------------------------
# Product cost and valuation
# ---------------------------------------------------------------------------
@login_required
@require_GET
def product_cost_valuation_view(request, product_id):
    """
    Display product cost history and valuation information.
    """

    require_inventory_permission(
        request,
        "inventory.can_view_product_cost",
    )

    product = load_product(
        product_id=product_id,
        request=request,
    )

    form = StockRevaluationForm(product=product)

    context = _context(
        product,
        form= form,
        include_valuation=True,
    )

    if request.headers.get("HX-Request"):
        return render(request, PARTIAL, context)

    return render(request, PAGE, context)

@login_required
@require_POST
def product_cost_update(request, product_id):
    """
    Manually change product cost.

    The valuation service is responsible for the cost change, journal
    adjustment, and cost history creation.
    """

    require_inventory_permission(
        request,
        "inventory.can_change_product_cost",
    )

    # Resolve the product against the active company before calling the
    # service. This prevents a user from submitting another company's ID.
    product = load_product(
        product_id=product_id,
        request=request,
    )

    form = StockRevaluationForm(
        request.POST,
        product=product,
    )

    if not form.is_valid():
        return htmx_error(
            request,
            _format_form_errors(form),
        )

    try:
        change_product_cost(
            product_id,
            form.cleaned_data["new_cost"],
            form.cleaned_data["reason"],
            user=request.user,
        )

    except ValidationError as e:
        return htmx_error(
            request,
            _validation_errors(e),
        )

    except Exception:
        logger.exception(
            "Cost change failed for product %s",
            product_id,
        )

        return htmx_error(
            request,
            ["Something went wrong while changing the cost."],
        )

    # Reload after the service has completed the valuation operation.


    return htmx_success(
        request,
        message="Cost changed successfully.",
        redirect_url=reverse("inventory:cost_valuation", args=[product_id]),
        target="#inventory-display"

    )
# ---------------------------------------------------------------------------
# Selling price / promotions
# These operations do not change product cost or stock valuation.
# ---------------------------------------------------------------------------
@login_required
@require_POST
def product_price_update(request, product_id):
    require_inventory_permission(
        request,
        "inventory.change_product",
    )

    try:
        with transaction.atomic():
            product = load_product(
                request=request,
                product_id=product_id,

            )
            # Same start date means edit the existing price record.
            try:
                start = parse_date(
                    request.POST.get("start_date", "")
                )
            except ValueError:
                start = None

            existing = None

            if start:
                existing = ProductPrice.objects.filter(
                    product=product,
                    start_date=start,
                ).first()

            form = ProductPriceForm(
                request.POST,
                instance=existing,
                product=product,
            )

            if not form.is_valid():
                return htmx_error(
                    request,
                    _format_form_errors(form),
                )

            form.save()

    except ValidationError as e:
        return htmx_error(
            request,
            _validation_errors(e),
        )

    except Exception:
        logger.exception(
            "Price change failed for product %s",
            product_id,
        )

        return htmx_error(
            request,
            ["Something went wrong while updating the price."],
        )

    message = (
        "Price updated successfully."
        if existing
        else "Price added successfully."
    )

    # Do not include cost history or valuation layers here. A user who can
    # change selling prices is not necessarily allowed to view product cost.


    return htmx_success(
        request,
        message=message,
        redirect_url=reverse("inventory:cost_valuation", args=[product_id]),
        target="#inventory-display"

    )


@login_required
@require_POST
def product_price_delete(request, price_id):
    require_inventory_permission(
        request,
        "inventory.change_product",
    )

    product_id = None

    try:
        with transaction.atomic():
            price = get_object_or_404(
                ProductPrice.objects.select_for_update().filter(
                    product__company=request.company,
                ),
                pk=price_id,
            )

            product_id = price.product_id

            today = timezone.localdate()

            # Do not delete a price that has already taken effect.
            if price.start_date and price.start_date <= today:
                return htmx_error(
                    request,
                    "Cannot delete this price because it is already effective. Create a new price record to update it.",
                )

            price.delete()

    except ValidationError as e:
        return htmx_error(
            request,
            _validation_errors(e),
        )

    except Exception:
        logger.exception(
            "Price delete failed for price %s",
            price_id,
        )

        return htmx_error(
            request,
            ["Something went wrong while deleting the price."],
        )

    return htmx_success(
        request,
        message="Price deleted successfully.",
        redirect_url=reverse(
            "inventory:cost_valuation",
            args=[product_id],
        ),
        target="#inventory-display"
    )






