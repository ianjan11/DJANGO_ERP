from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone
from decimal import Decimal
from django.db.models import Sum, DecimalField, Q
from django.db.models.functions import Coalesce



class ProductsCategory(models.Model):

    name = models.CharField(max_length=100)
    company = models.ForeignKey('core.Company', on_delete=models.CASCADE, related_name='products_categories')
    parent = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='children'
    )

    # Accounting Properties (can be inherited from parent)
    property_valuation_account = models.ForeignKey(
        "accounting.Account",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="valuation_categories"
    )

    property_stock_input_account = models.ForeignKey(
        "accounting.Account",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="stock_input_categories"
    )


    property_stock_output_account = models.ForeignKey(
        "accounting.Account",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="stock_output_categories"
    )

    property_cogs_account = models.ForeignKey(
        "accounting.Account",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="cogs_categories"
    )

    property_price_difference_account = models.ForeignKey(
        "accounting.Account",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="price_difference_categories"
    )

    # Optional improvements
    is_active = models.BooleanField(default=True)
    complete_name = models.CharField(max_length=255, editable=False)

    class Meta:
        unique_together = ('name', 'parent')  # Prevent duplicate names under same parent
        verbose_name_plural = "Product Categories"
        permissions = [
            ("can_manage_category_valuation", "Can configure category costing and valuation rules"),
        ]

    def __str__(self):
        return self.complete_name

    # -------------------------
    # 🔁 ACCOUNT INHERITANCE
    # -------------------------
    def get_valuation_account(self):
        if self.property_valuation_account:
            return self.property_valuation_account
        if self.parent:
            return self.parent.get_valuation_account()
        return None

    def get_stock_input_account(self):
        if self.property_stock_input_account:
            return self.property_stock_input_account
        if self.parent:
            return self.parent.get_stock_input_account()
        return None


    def get_stock_output_account(self):
        if self.property_stock_output_account:
            return self.property_stock_output_account
        if self.parent:
            return self.parent.get_stock_output_account()
        return None

    def get_cogs_account(self):
        if self.property_cogs_account:
            return self.property_cogs_account

        if self.parent:
            return self.parent.get_cogs_account()

        return None

    def get_price_difference_account(self):
        if self.property_price_difference_account:
            return self.property_price_difference_account

        if self.parent:
            return self.parent.get_price_difference_account()

        return None



    # -------------------------
    # 🌳 HIERARCHY UTILITIES
    # -------------------------
    def get_full_name(self):
        if self.parent:
            return f"{self.parent.get_full_name()} / {self.name}"
        return self.name

    # -------------------------
    # 🔒 VALIDATION
    # -------------------------
    def clean(self):
        # Prevent circular reference
        parent = self.parent
        while parent:
            if parent == self:
                raise ValidationError("Circular category hierarchy detected.")
            parent = parent.parent

    # -------------------------
    # 💾 SAVE OVERRIDE
    # -------------------------
    def save(self, *args, **kwargs):
        self.full_clean()  # ensure validation runs
        self.complete_name = self.get_full_name()
        super().save(*args, **kwargs)

class Product(models.Model):

    PURCHASE_METHOD = (
        ('purchase', 'On ordered quantities'),
        ('receive', 'On received quantities'),
    )

    COSTING_METHODS = (
        ('manual', 'Standard Price'),
        ('fifo', 'First In First Out (FIFO)'),
        ('average', 'Average Cost (AVCO)'),
    )
    PRODUCT_TYPES = (
        ('storable', 'Storable Product'),   # Paints, Pipes (Tracked in Stock)
        ('service', 'Service'),             # Labor, Consultancy (Not in Stock)
        ('consumable', 'Consumable'),       # Cleaning supplies (physical, not tracked as inventory)
    )

    INVOICING_METHOD_CHOICES = (
        ('order', 'On Order \u2014 invoiceable immediately, no fulfillment required'),
        ('delivery', 'On Delivery \u2014 invoiceable only once shipped to customer'),
    )

    REFUND_METHOD_CHOICES = (
        ('receiving', 'On Receiving - invoiceable immediately after receiving'),
    )

    VALUATION_METHODS = (
        ('manual', 'Manual (record cost, no accounting entries)'),
        ('automated', 'Automated (record cost and post accounting entries)'),
    )

    class Tracking(models.TextChoices):
        NONE = 'none', 'No Tracking'
        LOT = 'lot', 'By Lots'
        SERIAL = 'serial', 'By Unique Serial Number'

    # basic information
    name = models.CharField(max_length=100)
    sku = models.CharField(max_length=100)
    # Identifies *what the item is* for scanning (EAN13/UPC...). Different from `sku`,
    # which is your own internal reference and isn't necessarily what's printed on the item.
    barcode = models.CharField(max_length=64, null=True, blank=True)
    description = models.TextField(blank=True, null=True)
    company = models.ForeignKey('core.Company', on_delete=models.CASCADE, related_name='products')
    product_type = models.CharField(max_length=20, choices=PRODUCT_TYPES, default='storable')
    category = models.ForeignKey('inventory.ProductsCategory', on_delete=models.PROTECT)

    # How this product is tracked in the warehouse. Only meaningful for stockable
    # products -- a service can't be lot-tracked because it never sits in a location.
    tracking = models.CharField(max_length=10, choices=Tracking.choices, default=Tracking.NONE)
    # The single source of truth for StockQuant.quantity. Replaces the old free-text
    # `unit_of_measure` string, which couldn't convert kg <-> g or dozen <-> unit.
    uom = models.ForeignKey('inventory.Uom', on_delete=models.PROTECT, related_name='products_stock',
                            null=True, blank=True, verbose_name='Storage Unit of Measure')
    # UoM used when buying (kg, dozen...). Defaults to `uom`. Must be the same dimension.
    uom_po = models.ForeignKey('inventory.Uom', on_delete=models.PROTECT, related_name='products_purchase',
                               null=True, blank=True, verbose_name='Purchase Unit of Measure')

    # Pricing
    default_price = models.DecimalField(decimal_places=2, max_digits=12)
    # Written ONLY by the valuation service (receipts, manual revaluation, costing-method switch).
    # editable=False keeps it out of every ModelForm and admin form; the service writes it with
    # save(update_fields=[...]). Under FIFO it is informational: the cost of the oldest layer with
    # stock left. 4 decimals so a weighted average is not rounded away (matches ProductCosting).
    product_cost = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True, editable=False)
    max_discount_percent = models.DecimalField(decimal_places=2, max_digits=5, default=0)

    # Accounting
    revenue_account = models.ForeignKey(
        'accounting.Account', on_delete=models.PROTECT, null=True, blank=True,
        related_name='products_revenue', help_text='Income account for sales of this product')
    cogs_account = models.ForeignKey(
        'accounting.Account', on_delete=models.PROTECT, null=True, blank=True,
        related_name='products_cogs', help_text='Cost of goods sold account for this product')
    expense_account = models.ForeignKey(
        'accounting.Account', on_delete=models.PROTECT, null=True, blank=True, related_name='products_expense')

    costing_method = models.CharField(max_length=20, choices=COSTING_METHODS, default='average')
    inventory_valuation = models.CharField(max_length=20, choices=VALUATION_METHODS, default='automated')
    purchase_method = models.CharField(max_length=20, choices=PURCHASE_METHOD, default='receive',
                                       help_text='Control policy for vendor bills')
    sales_invoicing_method = models.CharField(max_length=20, choices=INVOICING_METHOD_CHOICES, default='order')
    return_invoicing_method = models.CharField(max_length=20, choices=REFUND_METHOD_CHOICES, default='receiving')

    # timestamp
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # tax
    sales_taxes = models.ManyToManyField('accounting.Tax', blank=True, related_name='products_sales')
    purchase_taxes = models.ManyToManyField('accounting.Tax', blank=True, related_name='products_purchase')

    weight = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)  # per storage UoM
    volume = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)

    class Meta:

        constraints = [
            models.UniqueConstraint(fields=["company", "sku"], name="product_sku_company_uniq"),
            models.UniqueConstraint(Lower("name"), "company", name="unique_product_name_company_ci"),
            models.UniqueConstraint(fields=["barcode", "company"], condition=Q(barcode__isnull=False),
                                    name="product_barcode_company_uniq"),
        ]

        permissions = [
            ("can_change_product_cost", "Can manually revalue product cost"),
            ("can_change_costing_method", "Can switch product costing method"),
            ("can_view_product_cost", "Can view product unit cost and valuation"),


            # data exchange: field-level
            ("export_pricing", "Can export product prices and discounts"),
            ("export_costing", "Can export product costing and valuation"),
            ("export_taxes", "Can export product sales and purchase taxes"),
            ("import_pricing", "Can import product prices and discounts"),
            ("import_costing", "Can import product costing method"),
            ("import_taxes", "Can import product sales and purchase taxes"),

        ]

    # -- stockability -------------------------------------------------------- #
    @property
    def is_stockable(self):
        """Only storable/consumable products can appear in a StockMove; a
        service is never received, moved, or sat in a location."""
        return self.product_type in ('storable', 'consumable')

    def _validate(self):
        if self.uom_po_id and self.uom_id and self.uom_po.category_id != self.uom.category_id:
            raise ValidationError(
                'The purchase Unit of Measure must be the same dimension as the storage Unit of Measure '
                f'({self.uom.category} vs {self.uom_po.category}).')
        if self.tracking == self.Tracking.SERIAL and self.uom_id and self.uom.rounding != Decimal('1'):
            raise ValidationError('A serial-tracked product needs a whole-unit storage Unit of Measure '
                                  '(rounding = 1), since a serial number cannot be a fraction of a unit.')
        if self.tracking != self.Tracking.NONE and not self.is_stockable:
            raise ValidationError(f'A {self.get_product_type_display()} product cannot be lot/serial tracked.')
        if self.is_stockable and not self.uom_id:
            raise ValidationError('A storable or consumable product needs a storage Unit of Measure.')
        self._check_costing_method_change()

    def has_open_moves(self):
        from inventory.models import StockMove
        return StockMove.objects.filter(product=self, status__in=StockMove.OPEN_STATUSES).exists()

    def _check_costing_method_change(self):
        """Changing the costing method of a product that holds stock (or has open moves) needs a
        conversion of its cost (opening layer, or average of the layers). That is done by
        change_costing_method(), which sets _costing_switch_via_service. A product with no stock
        and no open moves has nothing to convert, so a plain edit is fine."""
        if self._state.adding or not self.pk:
            return
        old = Product.objects.filter(pk=self.pk).values_list('costing_method', flat=True).first()
        if old is None or old == self.costing_method:
            return
        if getattr(self, '_costing_switch_via_service', False):
            return
        if self.available_stock() != 0 or self.has_open_moves():
            raise ValidationError(
                'This product has stock or open moves, so its costing method cannot be edited '
                'directly. Use the costing method change action, which converts the cost.')

    def clean(self):
        super().clean()
        self._validate()

    def save(self, *args, **kwargs):
        if not self.uom_po_id:
            self.uom_po_id = self.uom_id
        self._validate()
        super().save(*args, **kwargs)

    # -- stock ---------------------------------------------------------------- #
    def available_stock(self):
        from inventory.models import StockQuant
        total_quantity = (
            StockQuant.objects
            .filter(product=self)
            .aggregate(total=Coalesce(Sum('quantity'), 0, output_field=models.DecimalField()))['total']
        )
        return total_quantity

    def reserved_stock(self):
        from inventory.models import StockLocation
        """Stock already committed to an outgoing move that hasn't completed yet.
        Only counts moves *leaving* a stockable location (sales, returns to
        supplier, internal reservations) -- a pending *receipt* increases what's
        coming in, it doesn't commit anything that's already on the shelf, so it
        must not reduce `available_to_sale`."""
        from inventory.models import StockMove
        total_reserved = StockMove.objects.filter(
            product=self, status__in=StockMove.ACTIVE_STATUSES,
            source_location__usage=StockLocation.Usage.INTERNAL,
        ).aggregate(total=Coalesce(Sum('quantity'), 0, output_field=models.DecimalField()))['total']
        return total_reserved

    @property
    def available_to_sale(self):
        return self.available_stock() - self.reserved_stock()

    # -- pricing ---------------------------------------------------------------- #
    @property
    def profit_margin(self):
        """Margin on the CURRENT selling price, in percent: (price - cost) / price * 100.
        One meaning everywhere (margin on price, not markup on cost). Derived, never stored, so it
        cannot drift when either the price or the cost changes. None when there is nothing to compare."""
        price = self.get_current_price()
        if self.product_cost is None or not price:
            return None
        return ((price - self.product_cost) / price * 100).quantize(Decimal('0.01'))

    def minimum_price(self):
        """Lowest price a salesperson may quote: the current price less the maximum discount,
        and never below cost."""
        floor = self.get_current_price() * (Decimal('1') - self.max_discount_percent / Decimal('100'))
        if self.product_cost is not None:
            floor = max(floor, self.product_cost)
        return floor.quantize(Decimal('0.01'))

    def get_current_price(self):
        """The price in force today: the most recently started ProductPrice whose window contains
        today (a NULL end_date is open-ended), else default_price. If windows overlap, the latest
        start wins."""
        today = timezone.localdate()          # the columns are DateFields: compare dates, not datetimes
        price_obj = (self.prices
                     .filter(start_date__lte=today)
                     .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
                     .order_by('-start_date').first())
        return price_obj.price if price_obj else self.default_price

    @property
    def current_price(self):
        """The price in force today, readable by field name like default_price, so helpers that take a
        price_field (core.services.pricing_service.authoritative_price) can ask for it."""
        return self.get_current_price()

    def get_valuation_method(self):
        return self.inventory_valuation

    @property
    def posts_accounting(self):
        """'manual' valuation records cost but skips journal entries; _post_valuation checks this."""
        return self.inventory_valuation == 'automated'

    def get_costing_method(self):
        return self.costing_method

    def __str__(self):
        return self.name

class ProductPrice(models.Model):
    product = models.ForeignKey('inventory.Product', on_delete=models.CASCADE, related_name='prices')
    price = models.DecimalField(decimal_places=2, max_digits=12)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-start_date']
        unique_together = ('product', 'start_date')
        verbose_name = 'Product Price'
        verbose_name_plural = 'Product Prices'

    def clean(self):
        super().clean()
        if self.end_date and self.end_date < self.start_date:
            raise ValidationError('End date cannot be before start date.')

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.product.name} - {self.price} from {self.start_date}'

class ProductPackaging(models.Model):
    """A convenience/scanning layer on top of Product + UoM (Odoo: product.packaging).
    Maps one barcode (e.g. a case or box) to a fixed quantity of the product,
    expressed in the product's storage UoM. Scanning it should only look up
    that quantity for an order/move line -- it never changes how stock itself
    is counted or valued; the quant still moves in `product.uom`.
    """
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='packagings')
    company = models.ForeignKey('core.Company', on_delete=models.PROTECT, related_name='product_packagings',
                                editable=False)
    name = models.CharField(max_length=100, help_text="e.g. 'Box of 24', 'Pallet'")
    qty = models.DecimalField(max_digits=14, decimal_places=6, help_text="Quantity, in the product's storage UoM")
    barcode = models.CharField(max_length=64, null=True, blank=True)
    sequence = models.PositiveIntegerField(default=1)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ['product_id', 'sequence']
        constraints = [
            models.UniqueConstraint(fields=['barcode', 'company'], condition=Q(barcode__isnull=False),
                                    name='packaging_barcode_company_uniq'),
        ]

    def __str__(self):
        return f'{self.product.name} - {self.name}'

    def clean(self):
        super().clean()
        if self.qty is not None and self.qty <= 0:
            raise ValidationError('Packaging quantity must be greater than zero.')

    def save(self, *args, **kwargs):
        self.company_id = self.product.company_id
        self.full_clean(exclude=[f.name for f in self._meta.fields if f.name not in ('qty',)])
        super().save(*args, **kwargs)

    def resolve(self):
        """What scanning this barcode should populate on an order/move line:
        the product, the quantity this package represents, and the UoM it's in."""
        return {'product': self.product, 'qty': self.qty, 'uom': self.product.uom}

def resolve_barcode(code, company=None):
    from inventory.models import StockLot, StockLocation
    """Best-effort scan resolver: tries each barcode-bearing model in the order
    a picker's scan is most likely to mean it, and returns (kind, object) or
    (None, None). Callers that already know what they expect (e.g. "scan a
    location now") should query that model directly instead of this generic
    fallback -- context resolves ambiguity far better than a global lookup.
    """
    if not code:
        return None, None
    scoped = lambda qs: qs.filter(company=company) if company else qs

    obj = scoped(Product.objects.filter(barcode=code, active=True)).first()
    if obj:
        return 'product', obj

    obj = scoped(ProductPackaging.objects.filter(barcode=code, active=True)).first()
    if obj:
        return 'packaging', obj

    obj = scoped(StockLocation.objects.filter(barcode=code, active=True)).first()
    if obj:
        return 'location', obj

    # Lot "barcodes" are just the lot name; a bare name is ambiguous across
    # products (the unique key is product+name+company), so this is a
    # last-resort, first-match guess -- prefer looking lots up once the
    # product is already known from an earlier scan in the same session.
    obj = scoped(StockLot.objects.filter(name=code)).first()
    if obj:
        return 'lot', obj

    return None, None