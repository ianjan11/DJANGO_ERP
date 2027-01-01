
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import (
    Q,
    Sum,
    DecimalField,
    Value,
)
from django.db.models.functions import Coalesce
from django.shortcuts import render
from django.urls.base import reverse
from django.views.decorators.http import require_GET

from data_exchange.resources.inventory.product import ProductResource
from inventory.models import Product, ProductsCategory
from inventory.utils.permissions import (
    require_inventory_permission,
    _inventory_permissions,
)


@login_required
@require_GET
def stock_view(request):
    require_inventory_permission(
        request,
        "inventory.view_product",
    )

    require_inventory_permission(
        request,
        "inventory.view_productscategory",
    )

    company = request.company

    # ---------------------------------------------------------
    # PRODUCTS
    # ---------------------------------------------------------
    products = (
        Product.objects
        .filter(company=company)
        .order_by("-name")
    )

    # ---------------------------------------------------------
    # CATEGORY CHOICES
    # ---------------------------------------------------------
    category_choices = (
        ProductsCategory.objects
        .filter(company=company)
        .order_by("name")
    )

    # ---------------------------------------------------------
    # PRODUCT SEARCH
    # ---------------------------------------------------------
    search_product = (
        request.GET.get("product_search") or ""
    ).strip()

    if search_product:
        products = products.filter(
            Q(name__icontains=search_product)
            | Q(sku__icontains=search_product)
        )

    # ---------------------------------------------------------
    # CATEGORY FILTER
    # ---------------------------------------------------------
    product_category = (
        request.GET.get("product_category") or ""
    ).strip()

    if product_category:
        products = products.filter(
            category__company=company,
            category__name__icontains=product_category,
        )

    # ---------------------------------------------------------
    # COMPUTED STOCK
    # ---------------------------------------------------------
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

    # ---------------------------------------------------------
    # STOCK STATUS FILTER
    # ---------------------------------------------------------
    stock_status = request.GET.get("stock_status")

    if stock_status == "out":
        products = products.filter(
            computed_stock__lte=0,
        )

    elif stock_status == "ok":
        products = products.filter(
            computed_stock__gte=50,
        )

    elif stock_status == "low":
        products = products.filter(
            computed_stock__lte=50,
            computed_stock__gt=0,
        )

    # ---------------------------------------------------------
    # PAGINATION
    # ---------------------------------------------------------
    paginator = Paginator(products, 10)

    page_obj = paginator.get_page(
        request.GET.get("page")
    )

    # ---------------------------------------------------------
    # CONTEXT
    # ---------------------------------------------------------
    context = {
        "products": page_obj,
        "category_choices": category_choices,
        "permissions": _inventory_permissions(request),
        "delete_url": reverse("inventory:delete_product"),

    }

    # ---------------------------------------------------------
    # RESPONSE
    # ---------------------------------------------------------
    if request.headers.get("HX-Request"):
        return render(
            request,
            "inventory/stock/partials/stock_view_partial.html",
            context,
        )

    return render(
        request,
        "inventory/stock/stock_view.html",
        context,
    )
