
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from core.utils import htmx_error, htmx_success
from core.utils.format_errors import _format_form_errors
from core.utils.module import _render

from inventory.forms.product_form import ProductsCategoryForm
from inventory.models import ProductsCategory
from inventory.services.stock.category_accounts import (
    populate_category_accounts,
)
from inventory.utils.permissions import (
    require_inventory_permission,
    _inventory_permissions,
)


logger = logging.getLogger(__name__)

MODULE = "inventory"


# ==========================================================
# HELPERS
# ==========================================================

def _validation_errors(e):
    return (
        e.message_dict
        if hasattr(e, "message_dict")
        else {"__all__": e.messages}
    )


def _refresh_descendant_names(category):
    """
    complete_name is stored, so descendants become stale
    when a parent is renamed or moved.
    """

    for child in category.children.all():
        child.save()
        _refresh_descendant_names(child)


# ==========================================================
# EMPTY CATEGORY FORM
# ==========================================================

@login_required
@require_GET
def get_empty_category_form(request):

    require_inventory_permission(
        request,
        "inventory.add_productscategory",
    )

    form = ProductsCategoryForm(
        company=request.company,
    )

    context = {
        "form": form,
        "category": None,
        "back_url": reverse("inventory:view_categories"),
        "back_label": "Categories",
        "permissions": _inventory_permissions(request),
    }

    template = (
        "inventory/categories/partials/category_details_partial.html"
        if request.headers.get("HX-Request")
        else "inventory/categories/category_details.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


# ==========================================================
# CREATE CATEGORY
# ==========================================================

@login_required
@require_POST
def create_category_view(request):

    require_inventory_permission(
        request,
        "inventory.add_productscategory",
    )

    company = request.company

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
        )

    form = ProductsCategoryForm(
        request.POST,
        company=company,
    )

    if not form.is_valid():
        return htmx_error(
            request,
            _format_form_errors(form),
        )

    try:
        with transaction.atomic():

            category = form.save(commit=False)

            # Active company is authoritative.
            category.company = company

            # Populate accounting defaults only on creation.
            populate_category_accounts(category)

            category.save()

            form.save_m2m()

    except ValidationError as e:
        return htmx_error(
            request,
            _validation_errors(e),
        )

    except Exception:
        logger.exception(
            "Unexpected error while creating category."
        )

        return htmx_error(
            request,
            "Failed to create category due to an internal server error.",
        )

    return htmx_success(
        request,
        message="Successfully created category.",
    )


# ==========================================================
# EDIT CATEGORY
# ==========================================================

@login_required
@require_POST
def edit_category_view(request, category_id):

    require_inventory_permission(
        request,
        "inventory.change_productscategory",
    )

    company = request.company

    if not company:
        return htmx_error(
            request,
            "User has no company assigned.",
        )

    try:
        with transaction.atomic():

            category = get_object_or_404(
                ProductsCategory.objects.select_for_update(),
                pk=category_id,
                company=company,
            )

            form = ProductsCategoryForm(
                request.POST,
                instance=category,
                company=company,
            )

            if not form.is_valid():
                return htmx_error(
                    request,
                    _format_form_errors(form),
                )

            changed_fields = set(form.changed_data)

            # Do not repopulate accounting defaults here.
            # Clearing an account allows inheritance from
            # the parent or company default.
            category = form.save()

            if {"name", "parent"} & changed_fields:
                _refresh_descendant_names(category)

    except ValidationError as e:
        return htmx_error(
            request,
            _validation_errors(e),
        )

    except Exception:
        logger.exception(
            "Unexpected error while updating category %s.",
            category_id,
        )

        return htmx_error(
            request,
            "Failed to save category due to an internal server error.",
        )

    return htmx_success(
        request,
        "Category updated successfully.",
    )


# ==========================================================
# CATEGORY LIST
# ==========================================================

@login_required
@require_GET
def categories_view(request):

    require_inventory_permission(
        request,
        "inventory.view_productscategory",
    )

    categories = (
        ProductsCategory.objects
        .filter(company=request.company)
        .order_by("-name")
    )

    search_category = (
        request.GET.get("search_category") or ""
    ).strip()

    if search_category:
        categories = categories.filter(
            Q(name__icontains=search_category)
        )

    paginator = Paginator(categories, 10)

    page_obj = paginator.get_page(
        request.GET.get("page")
    )

    context = {
        "categories": page_obj,
        "permissions": _inventory_permissions(request),
    }

    template = (
        "inventory/categories/partials/categories_partial.html"
        if request.headers.get("HX-Request")
        else "inventory/categories/categories.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )


# ==========================================================
# CATEGORY DETAIL
# ==========================================================

@login_required
@require_GET
def category_detail_view(request, category_id):

    require_inventory_permission(
        request,
        "inventory.view_productscategory",
    )

    category = get_object_or_404(
        ProductsCategory,
        pk=category_id,
        company=request.company,
    )

    form = ProductsCategoryForm(
        company=request.company,
        instance=category,
    )

    context = {
        "category": category,
        "form": form,
        "back_url": reverse("inventory:view_categories"),
        "back_label": "Categories",
        "permissions": _inventory_permissions(request),
    }

    template = (
        "inventory/categories/partials/category_details_partial.html"
        if request.headers.get("HX-Request")
        else "inventory/categories/category_details.html"
    )

    return _render(
        request,
        template,
        context,
        default_module=MODULE,
    )
