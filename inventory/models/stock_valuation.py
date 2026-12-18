from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q


class StockValuationLayer(models.Model):
    """One FIFO cost layer. Only products with costing_method == 'fifo' have layers.

    Layer kinds (all signed from the stock's point of view):
      incoming  (receipt, customer return):  quantity > 0, remaining_quantity = quantity
      outgoing  (delivery, supplier return): quantity < 0, remaining_quantity = 0, value < 0
      revaluation:                           quantity = 0, value = delta (spread over open layers
                                             by adjusting their remaining_value)

    Written only by the valuation service. After creation a layer is immutable except for the
    consumption fields (remaining_quantity, remaining_value) and account_move, which is set once
    the journal entry exists.

    Lock order everywhere: product row -> layers -> quants.
    """

    SOURCE_TYPES = (
        ("RECEIPT", "Receipt"),
        ("DELIVERY", "Delivery"),
        ("CUSTOMER_RETURN", "Customer Return"),
        ("SUPPLIER_RETURN", "Supplier Return"),
        ("ADJUSTMENT", "Inventory Adjustment"),
        ("REVALUATION", "Inventory Revaluation"),
    )

    # The only fields that may change after the layer is created.
    MUTABLE_FIELDS = frozenset({"remaining_quantity", "remaining_value", "account_move"})

    product = models.ForeignKey("inventory.Product", on_delete=models.PROTECT, related_name="valuation_layers")
    company = models.ForeignKey("core.Company", on_delete=models.PROTECT, related_name="valuation_layers")
    lot = models.ForeignKey("inventory.StockLot", on_delete=models.PROTECT, null=True, blank=True,
                            related_name="valuation_layers")

    # What produced the layer. Null only for layers with no move (revaluation, some adjustments).
    # A move can create at most one layer (see constraint below).
    stock_move = models.ForeignKey("inventory.StockMove", on_delete=models.PROTECT, null=True, blank=True,
                                   related_name="valuation_layers")
    account_move = models.ForeignKey("accounting.AccountMove", on_delete=models.SET_NULL, null=True,
                                     blank=True, related_name="+")

    # Signed quantity entering (+) or leaving (-) valuation, in the product's storage UoM.
    quantity = models.DecimalField(max_digits=14, decimal_places=2)
    # Quantity of this layer still available for FIFO consumption. Only incoming layers carry any.
    # Default None so save() can tell "not provided" from a real zero.
    remaining_quantity = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True,
                                             default=None)
    # Value of the remaining quantity. Differs from remaining_quantity * unit_cost after a
    # revaluation, which adds value to the units still on hand without changing unit_cost.
    remaining_value = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True,
                                          default=None)

    # Cost per storage-UoM unit, company currency. Always >= 0 (outgoing layers: consumed value / qty).
    unit_cost = models.DecimalField(max_digits=14, decimal_places=4)
    # Signed value. None on creation means quantity * unit_cost.
    value = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True, default=None)

    source_type = models.CharField(max_length=30, choices=SOURCE_TYPES)
    reference = models.CharField(max_length=64, blank=True, help_text="Picking / document reference.")
    description = models.CharField(max_length=255, blank=True,
                                   help_text="Why, e.g. the reason of a revaluation.")

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # id breaks ties: layers created in one transaction can share a timestamp.
        ordering = ["created_at", "id"]
        indexes = [
            # The FIFO consumption query: open layers of a product, oldest first.
            models.Index(fields=["product", "company", "created_at", "id"],
                         condition=Q(remaining_quantity__gt=0),
                         name="svl_open_fifo_idx"),
            models.Index(fields=["product", "company", "remaining_quantity"], name="svl_product_remaining_idx"),
        ]
        constraints = [
            # A move can never create two layers.
            models.UniqueConstraint(fields=["stock_move"], condition=Q(stock_move__isnull=False),
                                    name="svl_one_layer_per_move"),
            # No negative remaining stock. Drop this if you later allow negative layers (Odoo-style).
            models.CheckConstraint(condition=Q(remaining_quantity__gte=0) | Q(remaining_quantity__isnull=True),
                                   name="svl_remaining_qty_gte_0"),
            models.CheckConstraint(condition=Q(remaining_value__gte=0) | Q(remaining_value__isnull=True),
                                   name="svl_remaining_value_gte_0"),
            models.CheckConstraint(condition=Q(unit_cost__gte=0), name="svl_unit_cost_gte_0"),
            # Only revaluation layers may have zero quantity.
            models.CheckConstraint(condition=~Q(quantity=0) | Q(source_type="REVALUATION"),
                                   name="svl_zero_qty_only_revaluation"),
            # Only incoming layers carry remaining stock, and never more than they brought in.
            models.CheckConstraint(
                condition=Q(quantity__gt=0, remaining_quantity__lte=F("quantity"))
                | Q(remaining_quantity=0),
                name="svl_remaining_within_quantity"),
            # A fully consumed layer holds no value, so rounding dust cannot linger.
            models.CheckConstraint(condition=Q(remaining_quantity__gt=0) | Q(remaining_value=0),
                                   name="svl_empty_layer_no_value"),
            # Value has the sign of the quantity (revaluation layers can go either way).
            models.CheckConstraint(
                condition=Q(source_type="REVALUATION")
                | (Q(quantity__gt=0, value__gte=0) | Q(quantity__lt=0, value__lte=0)),
                name="svl_value_sign_matches_qty"),
        ]

    def __str__(self):
        return f"{self.product.name} {self.quantity} @ {self.unit_cost} ({self.source_type})"

    # ------------------------------------------------------------------ helpers
    @property
    def is_incoming(self):
        return self.quantity > 0

    # ------------------------------------------------------------------ validation
    def clean(self):
        super().clean()
        if self.product_id and self.product.costing_method != "fifo":
            raise ValidationError(
                f"{self.product.name} is costed by {self.product.costing_method}; "
                "only FIFO products have valuation layers.")
        if self.product_id and self.company_id and self.product.company_id != self.company_id:
            raise ValidationError("Layer company must match the product's company.")
        if self.stock_move_id and self.stock_move.product_id != self.product_id:
            raise ValidationError("The stock move belongs to a different product.")
        if self.lot_id and self.lot.product_id != self.product_id:
            raise ValidationError(f'Lot "{self.lot.name}" belongs to a different product.')

    # ------------------------------------------------------------------ save
    def save(self, *args, **kwargs):
        if not self._state.adding:
            fields = kwargs.get("update_fields")
            if fields is None or not set(fields) <= self.MUTABLE_FIELDS:
                raise ValidationError(
                    "Valuation layers are immutable; only remaining_quantity, remaining_value "
                    "and account_move can be updated (pass update_fields).")
            return super().save(*args, **kwargs)

        if self.product_id and not self.company_id:
            self.company_id = self.product.company_id

        # `is None`, not `not value`: a legitimate zero (e.g. a free receipt) must stay zero.
        if self.value is None:
            self.value = (self.quantity * self.unit_cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        # Only incoming layers carry stock; outgoing and revaluation layers start empty.
        if self.remaining_quantity is None:
            self.remaining_quantity = max(self.quantity, Decimal("0"))
        if self.remaining_value is None:
            self.remaining_value = self.value if self.remaining_quantity > 0 else Decimal("0")

        self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Valuation layers cannot be deleted; post a correcting layer instead.")