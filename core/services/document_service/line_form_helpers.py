from django.forms import Select
from core.services.currency_exchange_service import CurrencyConversionError, exchange_price, currency_id
from inventory.models import Product, ProductPrice, StockQuant
from inventory.services.cost_and_valuation.valuation_and_costing_service import _storage_qty
from purchases.models import PurchaseOrder
from datetime import datetime
import logging
from django.utils import timezone
from decimal import Decimal, ROUND_HALF_UP
from django.db.models import DecimalField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce



logger = logging.getLogger(__name__)
PURCHASE_MOVE_TYPES = ("in_invoice", "in_refund")

from django import forms
from django.forms import BaseInlineFormSet


class BaseLineInlineFormSet(BaseInlineFormSet):
    """
    Base FormSet for line items across Account Moves, Sales Orders, and Purchase Orders.
    Ensures `doc` is automatically forwarded to all forms (including `empty_form`).
    """

    def get_form_kwargs(self, index):
        """Forward parent document instance (`self.instance`) as `doc` to every form."""
        kwargs = super().get_form_kwargs(index)
        kwargs['doc'] = self.instance
        return kwargs

    def clean(self):
        """Validate that at least one valid non-deleted line item exists."""
        super().clean()

        if any(self.errors):
            return

        has_valid_item = False

        for form in self.forms:
            if not form.is_valid() or not hasattr(form, 'cleaned_data'):
                continue

            # Skip deleted rows
            if form.cleaned_data.get('DELETE'):
                continue

            # Skip empty/unfilled rows (if custom form method exists)
            if hasattr(form, 'is_empty_row') and form.is_empty_row():
                continue

            product = form.cleaned_data.get('product')
            quantity = form.cleaned_data.get('quantity')

            # Validate valid line entry
            if product and quantity and quantity > 0:
                has_valid_item = True
                break

        if not has_valid_item:
            raise forms.ValidationError("Please add at least one line item with a valid product and quantity.")


def _as_date(value):
    if isinstance(value, datetime):
        return timezone.localtime(value).date() if timezone.is_aware(value) else value.date()
    return value or timezone.localdate()


class ProductSelect(Select):

    def __init__(self, *args, document=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.document = document
        self._product_cache = None
        self._current_prices = {}          # product pk -> price in force today (see _load_current_prices)
        self._convert_ctx = None
        self._convert_ctx_computed = False

    def _get_products(self):
        if self._product_cache is None:
            choice_pks = [
                str(val) for val, _ in self.choices
                if val and str(val).isdigit()
            ]
            if choice_pks:
                # On hand = the quants, exactly what Product.available_stock() sums. A subquery rather
                # than a join: no dependence on the quant's related_name, and it cannot multiply rows.
                on_hand = (StockQuant.objects
                           .filter(product=OuterRef('pk'))
                           .order_by()
                           .values('product')
                           .annotate(total=Sum('quantity'))
                           .values('total'))
                products = (
                    Product.objects.filter(pk__in=choice_pks)
                    .select_related('uom', 'uom_po')        # _default_unit_price converts UoMs per option
                    .annotate(
                        stock=Coalesce(
                            Subquery(on_hand, output_field=DecimalField(max_digits=14, decimal_places=2)),
                            Value(Decimal('0.00')),
                            output_field=DecimalField(max_digits=14, decimal_places=2)
                        )
                    )
                )
            else:
                products = Product.objects.none()

            self._product_cache = {str(p.pk): p for p in products}
            self._current_prices = self._load_current_prices(p.pk for p in self._product_cache.values())

        return self._product_cache

    def _get_product(self, pk):
        return self._get_products().get(str(pk))


    @staticmethod
    def _load_current_prices(product_pks):
        """{product pk: price in force today}, for products that have an active ProductPrice window.
        Same rule as Product.get_current_price (a NULL end_date is open-ended; the latest start wins),
        in one query instead of one per option. Products missing from the dict use default_price."""
        today = timezone.localdate()
        rows = (ProductPrice.objects
                .filter(product_id__in=list(product_pks), start_date__lte=today)
                .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
                .order_by('product_id', '-start_date')
                .values_list('product_id', 'price'))
        current = {}
        for product_id, price in rows:
            current.setdefault(product_id, price)          # first row per product = latest start
        return current

    def _default_unit_price(self, product):

        if not self._is_purchase_side():
            return self._current_prices.get(
                product.pk,
                product.default_price,
            )

        cost = product.product_cost

        if cost is None:
            return None

        if not product.uom_id:
            result = cost
        else:
            result = (
                    cost
                    * _storage_qty(
                Decimal("1"),
                product.uom_po,
                product,
            )
            )

        return Decimal(str(result)).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )

    def _is_purchase_side(self):
        document = self.document
        if not document:
            return False
        return (
            isinstance(document, PurchaseOrder)
            or getattr(document, "move_type", None) in PURCHASE_MOVE_TYPES
        )

    def _get_convert_ctx(self):
        """(company, currency, date) when conversion is needed, else None. Computed once."""
        if self._convert_ctx_computed:
            return self._convert_ctx
        self._convert_ctx_computed = True

        document = self.document
        company = getattr(document, "company", None)
        currency = getattr(document, "currency", None)
        if company and currency and currency_id(currency) != currency_id(company.currency):
            date = _as_date(getattr(document, "issue_date", None) or getattr(document, "order_date", None))
            self._convert_ctx = (company, currency, date)
        return self._convert_ctx

    def _convert(self, amount):
        """Returns (converted_amount, ok). ok is False when a rate is missing."""
        ctx = self._get_convert_ctx()
        if ctx is None:
            return amount, True
        company, currency, date = ctx
        try:
            return exchange_price(amount, company.currency, currency, company=company, date=date), True
        except CurrencyConversionError:
            logger.warning("No rate %s -> %s on %s", company.currency, currency, date)
            return None, False

    def create_option(self, name, value, label, selected, index, **kwargs):
        option = super().create_option(name, value, label, selected, index, **kwargs)
        if not value:
            return option

        raw_value = value.value if hasattr(value, "value") else value
        product = self._get_product(raw_value)
        if not product:
            return option

        attrs = option["attrs"]
        base_price = self._default_unit_price(product)

        if base_price is None:
            # No cost yet: leave the price empty so the user must enter it. A silent 0 would book a
            # free receipt and drag an average cost down.
            attrs["data-price-company"] = ""
            attrs["data-price"] = ""
            attrs["data-cost-missing"] = "1"
        else:
            price, ok = self._convert(base_price)
            attrs["data-price-company"] = str(base_price)  # company currency, for client-side recalculation
            if ok:
                attrs["data-price"] = str(price)
            else:
                attrs["data-price"] = ""                   # unknown: don't show an unconverted price
                attrs["data-rate-missing"] = "1"

        attrs["data-stock"] = str(product.stock)
        attrs["data-max-discount-percent"] = str(product.max_discount_percent or 0)
        attrs["data-description"] = str(product.description or product.name)
        return option