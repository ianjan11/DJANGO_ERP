from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from accounting.services.account_move_services.opening_stock_account_move import (
    create_opening_stock_account_move,
)
from inventory.models import Product, StockQuant, StockValuationLayer
from inventory.services.cost_and_valuation import fifo_valuation as fifo
from inventory.services.cost_and_valuation.change_product_cost import change_product_cost


class OpeningStockService:

    def __init__(self, company, user, rows):
        self.company = company
        self.user = user
        self.rows = rows

    # ------------------------------------------------------------------ validation
    def validate_cost_and_stock(self, rows):
        errors = []
        for index, row in enumerate(rows, start=1):
            quantity = row.get("counted_quantity")
            cost = row.get("opening_cost")
            if quantity is None or quantity <= Decimal("0"):
                errors.append(f"Line {index}: Opening quantity must be greater than zero.")
            if cost is None or cost <= Decimal("0"):
                errors.append(f"Line {index}: Opening cost must be greater than zero.")
        if errors:
            raise ValidationError(errors)

    def validate_rows(self, rows):
        errors = []
        submitted = set()
        existing_by_product = {}     # one query per product, not per row

        for index, row in enumerate(rows, start=1):
            product, location, lot = row["product"], row["location"], row.get("lot")

            if product.company_id != self.company.pk:
                errors.append(f"Line {index}: Product does not belong to this company.")
            if location.company_id != self.company.pk:
                errors.append(f"Line {index}: Location does not belong to this company.")
            if not product.is_stockable:
                errors.append(f"Line {index}: {product.name} cannot be held in stock.")
            if not location.is_stockable:
                errors.append(f"Line {index}: {location.complete_name} cannot hold stock.")

            dimension = (product.pk, location.pk, lot.pk if lot else None)
            if dimension in submitted:
                errors.append(f"Line {index}: This product, location and lot combination appears more than once.")
                continue
            submitted.add(dimension)

            if product.pk not in existing_by_product:
                existing_by_product[product.pk] = set(
                    StockQuant.objects.filter(company=self.company, product=product)
                    .values_list("location_id", "lot_id"))
            if (location.pk, lot.pk if lot else None) in existing_by_product[product.pk]:
                errors.append(
                    f"Line {index}: {product} already has a stock quant at {location} for the selected lot.")

        if errors:
            raise ValidationError(errors)

    def validate_opening_stock(self):
        if not self.rows:
            raise ValidationError("At least one opening stock line is required.")
        self.validate_cost_and_stock(self.rows)
        self.validate_rows(self.rows)
        return self.rows

    # ------------------------------------------------------------------ execution
    @transaction.atomic
    def complete_opening_stock(self):
        """
        1. one consistent cost per product   2. set the product cost
        3. write the quants                  4. post Dr Inventory / Cr Opening Balance Equity
        Everything runs in one transaction: a failure in the accounting step rolls back stock and cost.
        Returns {"quants": [...], "move": AccountMove | None}.
        """
        rows = self.validate_opening_stock()

        costs, products = {}, {}
        for row in rows:
            product, cost = row["product"], row["opening_cost"]
            if costs.setdefault(product.pk, cost) != cost:
                raise ValidationError(
                    f"{product.name}: opening cost must be consistent across all opening-stock lines.")
            products[product.pk] = product

        # Preflight. Lock the products (pk order, same as change_product_cost) so the checks below
        # cannot race a receipt, then validate everything BEFORE any write.
        locked = {p.pk: p for p in Product.objects.select_for_update()
                  .filter(pk__in=products).order_by("pk")}
        products = locked
        errors = []
        for pk, product in products.items():
            cost = costs[pk]
            if product.available_stock() != 0:
                errors.append(f"{product.name} already has stock on hand; opening stock is only for "
                              "products with none (a new 'initial' cost would distort its value).")
            if product.costing_method == "fifo" and StockValuationLayer.objects.filter(
                    product=product, company_id=product.company_id, remaining_quantity__gt=0).exists():
                errors.append(f"{product.name} has open FIFO layers but no stock; reconcile them first.")
            # Same rule as change_product_cost, but checked even when the cost is unchanged
            # (the price may have been lowered since the cost was set).
            if cost >= product.default_price:
                errors.append(f"{product.name}: opening cost {cost} must be lower than the default "
                              f"selling price {product.default_price}.")
            current = product.get_current_price()
            if cost >= current:
                errors.append(f"{product.name}: opening cost {cost} is not below the price in force "
                              f"today ({current}).")
        if errors:
            raise ValidationError(errors)

        # Cost first, so the quants and the entry are valued at the same number.
        # change_product_cost raises when the cost is unchanged (e.g. ProductForm already set the
        # opening cost on a new product), so only call it when the cost really differs. The product
        # has no stock here, so revaluation = 0 and it posts no journal entry of its own.
        for pk in sorted(costs):
            if products[pk].product_cost == costs[pk]:
                continue
            change_product_cost(pk, costs[pk], "Initial cost", user=self.user)

        entries = []
        for row in rows:
            product, location, lot = row["product"], row["location"], row.get("lot")
            StockQuant.apply(product.pk, location, row["counted_quantity"], lot=lot)
            quant = StockQuant.objects.select_related("product", "location", "lot").get(
                product=product, location=location, lot=lot, package=None)
            entries.append((quant, costs[product.pk]))

        # FIFO value lives in layers: open one per quant, or the first delivery is refused
        # ("FIFO layers hold 0 ...").
        fifo_products = {}
        for quant, cost in entries:
            product = quant.product
            if product.costing_method != "fifo":
                continue
            StockValuationLayer.objects.create(
                product=product, company_id=self.company.pk, lot_id=quant.lot_id,
                quantity=quant.quantity, unit_cost=Decimal(str(cost)),
                source_type="ADJUSTMENT", reference="Opening stock",
                description="Opening stock layer")
            fifo_products[product.pk] = product
        for product in fifo_products.values():
            fifo.sync_product_cost(product)

        move = create_opening_stock_account_move(
            company=self.company, user=self.user, entries=entries)

        return {"quants": [q for q, _ in entries], "move": move}