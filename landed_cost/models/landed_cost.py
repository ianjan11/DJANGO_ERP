from django.db import models

class LandedCostMethod(models.TextChoices):

    BY_VALUE = (
        "value",
        "By Purchase Value"
    )

    BY_QUANTITY = (
        "quantity",
        "By Quantity"
    )

    BY_WEIGHT = (
        "weight",
        "By Weight"
    )

    BY_VOLUME = (
        "volume",
        "By Volume"
    )



class LandedCost(models.Model):

    company = models.ForeignKey(
        "core.Company",
        on_delete=models.PROTECT,
        related_name="landed_costs"
    )

    name = models.CharField(
        max_length=100,
        unique=True
    )

    date = models.DateField()

    state = models.CharField(
        max_length=20,
        choices=[
            ("draft", "Draft"),
            ("confirmed", "Confirmed"),
            ("cancelled", "Cancelled"),
        ],
        default="draft"
    )

    allocation_method = models.CharField(
        max_length=20,
        choices=LandedCostMethod.choices,
        default="value"
    )

    currency = models.ForeignKey(
        "core.Currency",
        on_delete=models.PROTECT
    )

    journal = models.ForeignKey(
        "accounting.Journal",
        on_delete=models.PROTECT
    )

    created_by = models.ForeignKey(
        "users.User",
        on_delete=models.PROTECT
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )


    currency_rate = models.DecimalField(max_digits=18, decimal_places=6, default=1)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    account_move = models.ForeignKey("accounting.AccountMove", null=True, blank=True,
                                     on_delete=models.PROTECT, related_name="landed_costs")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "name"], name="landed_cost_company_name_uniq"),
        ]


    def __str__(self):
        return self.name



class LandedCostLine(models.Model):

    landed_cost = models.ForeignKey(
        LandedCost,
        related_name="lines",
        on_delete=models.CASCADE
    )


    description = models.CharField(
        max_length=255
    )


    account = models.ForeignKey(
        "accounting.Account", on_delete=models.PROTECT,
        help_text="Account credited when the cost is capitalized (e.g. freight clearing / accrued cost)")
    amount = models.DecimalField(max_digits=14, decimal_places=2)  # may be negative for a correction

    class Meta:
        constraints = [models.CheckConstraint(condition=~models.Q(amount=0), name="landed_cost_line_nonzero")]

    def __str__(self):
        return self.description




class LandedCostReceipt(models.Model):


    landed_cost = models.ForeignKey(LandedCost, related_name="receipts", on_delete=models.CASCADE)
    picking = models.ForeignKey("inventory.StockPicking", on_delete=models.PROTECT, related_name="landed_costs")

    class Meta:
        unique_together = ("landed_cost", "picking")






class LandedCostAllocations(models.Model):

    landed_cost = models.ForeignKey(
        LandedCost,
        related_name="allocations",
        on_delete=models.CASCADE
    )

    product = models.ForeignKey(
        "inventory.Product",
        on_delete=models.PROTECT
    )

    lot = models.ForeignKey(
        "inventory.StockLot",
        null=True,
        blank=True,
        on_delete=models.PROTECT
    )

    quantity = models.DecimalField(
        max_digits=14,
        decimal_places=4
    )

    additional_value = models.DecimalField(
        max_digits=14,
        decimal_places=2
    )

    stock_move = models.ForeignKey("inventory.StockMove", on_delete=models.PROTECT)

    inventory_value = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    # still on hand
    cogs_value = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["landed_cost", "stock_move"], name="landed_alloc_move_uniq"),
            models.CheckConstraint(
                condition=models.Q(additional_value=models.F("inventory_value") + models.F("cogs_value")),
                name="landed_alloc_split_sums"),
        ]