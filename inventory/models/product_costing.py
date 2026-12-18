from decimal import Decimal
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

class ProductCosting(models.Model):
    """One change to a product's cost (AVCO or standard). Append-only.

    `Product.product_cost` is only a cache of the latest `new_cost`; this table is the history.
    FIFO products never write here: their cost history lives in StockValuationLayer.

    Written only by the valuation service (change_product_cost), never by forms or views.
    Two sources:
      RECEIPT: a validated receipt move at a different price moved the average (AVCO only;
               standard-cost receipts do not change cost, their variance goes to accounting).
      MANUAL:  a user changed the cost; `revaluation_amount` is the effect on stock on hand.
    """

    class Source(models.TextChoices):
        RECEIPT = 'RECEIPT', 'Receipt'
        MANUAL = 'MANUAL', 'Manual revaluation'
        LANDED_COST = 'LANDED_COST', 'Landed cost'  # new

     # new

    product = models.ForeignKey('inventory.Product', on_delete=models.PROTECT, related_name='cost_history')
    company = models.ForeignKey('core.Company', on_delete=models.PROTECT, related_name='product_costings')
    source = models.CharField(max_length=12, choices=Source.choices)

    # Snapshot: the method in force when the change happened (the product can be switched later).
    costing_method = models.CharField(max_length=20)

    # Receipt only. OneToOne-like: a move can move the average only once.
    stock_move = models.ForeignKey('inventory.StockMove', null=True, blank=True,
                                   on_delete=models.PROTECT, related_name='costings')

    old_cost = models.DecimalField(max_digits=14, decimal_places=4)
    new_cost = models.DecimalField(max_digits=14, decimal_places=4)

    # Quantity on hand BEFORE this change, in storage UoM. For a receipt this excludes the
    # received quantity (quants are already updated when valuation runs).
    qty_before = models.DecimalField(max_digits=14, decimal_places=2)

    # Receipt only: what came in and at what unit cost (storage UoM, company currency).
    incoming_qty = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True)
    incoming_unit_cost = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)

    # Value effect on existing stock: (new_cost - old_cost) * max(qty_before, 0) for MANUAL, else 0.
    # Positive = revaluation gain, negative = loss. This is what accounting posts.
    revaluation_amount = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal('0'))

    reason = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name='+')
    account_move = models.ForeignKey('accounting.AccountMove', null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    landed_cost = models.ForeignKey('landed_cost.LandedCost', null=True, blank=True,
                                    on_delete=models.PROTECT, related_name='costings')

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = 'Product Costing'
        verbose_name_plural = 'Product Costings'
        indexes = [
            models.Index(fields=['product', '-created_at', '-id'], name='product_costing_latest_idx'),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(old_cost__gte=0) & Q(new_cost__gte=0),
                                   name='product_costing_cost_gte_0'),
            # One cost record per receipt move.
            models.UniqueConstraint(fields=['stock_move'], condition=Q(stock_move__isnull=False),
                                    name='product_costing_move_uniq'),
            # Receipt rows must carry their receipt data...
            models.CheckConstraint(
                condition=~Q(source='RECEIPT') | (Q(stock_move__isnull=False)
                                                  & Q(incoming_qty__gt=0)
                                                  & Q(incoming_unit_cost__isnull=False)),
                name='product_costing_receipt_fields'),
            # ...manual rows must say why, and carry no receipt data.
            models.CheckConstraint(
                condition=~Q(source='MANUAL') | (~Q(reason='')
                                                 & Q(stock_move__isnull=True)
                                                 & Q(incoming_qty__isnull=True)),
                name='product_costing_manual_fields'),

            # new constraints
            models.CheckConstraint(condition=~Q(source='LANDED_COST') | Q(landed_cost__isnull=False),
                                   name='product_costing_landed_fields'),

            models.UniqueConstraint(fields=['landed_cost', 'product'], condition=Q(landed_cost__isnull=False),
                                    name='product_costing_landed_uniq'),
        ]

    def __str__(self):
        return f'{self.product} {self.old_cost} -> {self.new_cost} ({self.source})'

    # ------------------------------------------------------------------ append-only
    def clean(self):
        super().clean()
        if self.costing_method == 'fifo':
            raise ValidationError('FIFO products record cost in valuation layers, not here.')

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('Cost records are append-only; create a new change instead.')
        if self.product_id and not self.company_id:
            self.company_id = self.product.company_id
        self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Cost records cannot be deleted.')