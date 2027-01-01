from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q, Sum, DecimalField, Value
from django.db.models.functions import Coalesce
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET

from core.utils.template_resolver import resolve_template
from inventory.models import Product, ProductsCategory
from inventory.utils.permissions import (
    require_inventory_permission,
    _inventory_permissions,
)


@login_required
@require_GET
def stock_view(request):
    require_inventory_permission(request, "inventory.view_product")
    require_inventory_permission(request, "inventory.view_productscategory")

    company = request.company

    # Products
    products = (
        Product.objects
        .filter(company=company)
        .order_by("-name")
    )

    # Category choices
    category_choices = (
        ProductsCategory.objects
        .filter(company=company)
        .order_by("name")
    )

    # Search
    search_product = (request.GET.get("product_search") or "").strip()

    if search_product:
        products = products.filter(
            Q(name__icontains=search_product)
            | Q(sku__icontains=search_product)
        )

    # Category
    product_category = (request.GET.get("product_category") or "").strip()

    if product_category:
        products = products.filter(
            category__company=company,
            category__name__icontains=product_category,
        )

    # Stock annotation
    stock_decimal_field = DecimalField(
        max_digits=24,
        decimal_places=6,
    )

    products = products.annotate(
        computed_stock=Coalesce(
            Sum(
                "quants__quantity",
                filter=(
                    Q(quants__company=company)
                    & Q(quants__location__company=company)
                    & Q(quants__location__usage="internal")
                ),
            ),
            Value(
                Decimal("0"),
                output_field=stock_decimal_field,
            ),
            output_field=stock_decimal_field,
        )
    )

    # Stock status
    stock_status = request.GET.get("stock_status") or ""

    if stock_status == "out":
        products = products.filter(computed_stock__lte=0)

    elif stock_status == "ok":
        products = products.filter(computed_stock__gt=50)

    elif stock_status == "low":
        products = products.filter(
            computed_stock__gt=0,
            computed_stock__lte=50,
        )

    # Pagination
    paginator = Paginator(products, 10)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = {
        "products": page_obj,
        "category_choices": category_choices,
        "permissions": _inventory_permissions(request),
        "delete_url": reverse("inventory:delete_product"),
    }

    # HTMX only refreshes the table and pagination.
    template = resolve_template(
        request,
        search_template="inventory/stock/partials/product_table.html",
        partial_template="inventory/stock/partials/stock_view_partial.html",
        main_template="inventory/stock/stock_view.html",
    )

    return render(request, template, context)

