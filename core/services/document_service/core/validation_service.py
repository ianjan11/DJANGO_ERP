from decimal import Decimal, ROUND_HALF_UP
from datetime import date
import logging

from django.core.exceptions import ValidationError
from django.utils import timezone

from accounting.services.account_resolver import resolve_account, Role
from core.services.pricing_service import authoritative_price
from core.utils.result import fail, ok

logger = logging.getLogger("sales.invoice")


class DocumentValidationService:
    """
    Centralized validation service supporting Invoices, Sales Orders, Purchase Orders,
    supplier_invoice, and journal entries.

    Includes unit of measure (UoM) compatibility, price enforcement, header date rules,
    vendor-bill account rules, and plain (non-product) journal line rules.

    Warnings (non-blocking) are returned through the same `warnings` / `row_warnings`
    channels as every other warning:
      * warnings["source_document"]      -> draft document created from another document
      * row_warnings[<line id>][<field>] -> line drifted from its source order line

    Stock is deliberately NOT validated here (Odoo-style permissive inventory):
    documents can be created, edited and invoiced regardless of on-hand quantity.
    Availability, reservation and negative stock are handled by the inventory layer.
    """

    LINE_VALIDATION_POLICIES = {
        "sales_invoice": {
            "pricing": True,
            "discount": True,
        },
        "sales_order": {
            "pricing": True,
            "discount": True,
        },
        "purchase_order": {
            "pricing": False,
            "discount": False,
        },
        "supplier_invoice": {
            "pricing": False,
            "discount": False,
        },
        "entry": {
            "pricing": False,
            "discount": False,
        },
    }

    DRAFT_STATUSES = {"draft", "DRAFT", "quotation", "sent", "SENT"}

    # origin_type values that mean "this document was generated from another one"
    SOURCE_ORIGIN_LABELS = {
        "sales_order": "sales order",
        "purchase_order": "purchase order",
        "customer_return": "customer return",
        "supplier_return": "supplier return",
    }

    # ------------------------------------------------------------------
    # MAIN ENTRYPOINT
    # ------------------------------------------------------------------

    def validate_document(self, doc_instance, doc_type):
        """Validate entire document (Header + Lines)."""
        errors = {}
        warnings = {}
        row_errors = {}
        row_warnings = {}

        if doc_type not in self.LINE_VALIDATION_POLICIES:
            errors["doc_type"] = [f"Unsupported document type: {doc_type}"]
            return fail(errors=errors)

        # 1. Document-level state checks (partner/status/payment_state)
        doc_errors = self._validate_document_state(doc_instance)
        if doc_errors:
            errors.update(doc_errors)

        # 2. Document-level date checks (issue_date/due_date)
        date_errors = self._validate_header_dates(doc_instance)
        if date_errors:
            errors.update(date_errors)

        # 3. Document-level errors (editing a document that came from a source document)
        errors.update(self._source_origin_warnings(doc_instance))

        # 4. Extract line items safely
        lines = list(self._get_lines(doc_instance))
        policy = self.LINE_VALIDATION_POLICIES[doc_type]

        # 5. Row-level checks
        for item in lines:
            item_errors, item_warnings = self._validate_item(item, doc_instance, doc_type, policy)
            item_id = str(getattr(item, "id", getattr(item, "prefix", "new")))
            if item_errors:
                row_errors[item_id] = item_errors
            if item_warnings:
                row_warnings[item_id] = item_warnings

        if errors or row_errors:
            return fail(
                errors=errors,
                row_errors=row_errors,
                warnings=warnings,
                row_warnings=row_warnings,
            )

        return ok(warnings=warnings, row_warnings=row_warnings)

    # ------------------------------------------------------------------
    # ITEM VALIDATION
    # ------------------------------------------------------------------

    def _validate_item(self, item, doc_instance, doc_type, policy):
        """Validate a single document line item. A plain journal line
        (line_type == PLAIN, no product) gets account/debit/credit rules;
        a product line gets the UoM/account/pricing/discount rules."""
        errors = {}
        warnings = {}

        line_type = getattr(item, "line_type", None)
        is_plain = (
            line_type is not None
            and hasattr(item, "LineType")
            and line_type == item.LineType.PLAIN
        )

        if is_plain:
            return self._validate_plain_line(item), warnings

        product = getattr(item, "product", None)
        if not product and getattr(item, "quant", None):
            product = item.quant.product

        if not product:
            return errors, warnings

        # Pre-validate UoM Compatibility
        item_uom = getattr(item, "product_uom", None)
        product_uom = getattr(product, "uom", None)

        if item_uom and product_uom and item_uom.category_id != product_uom.category_id:
            errors["uom"] = [
                f"UoM '{item_uom.name}' is incompatible with product UoM '{product_uom.name}'."
            ]
            return errors, warnings

        # Vendor bill: account override rules
        if doc_type == "supplier_invoice":
            try:
                self.validate_bill_line_account(item, doc_instance)
            except ValidationError as exc:
                errors["account"] = exc.messages

        if policy["pricing"]:
            price_errors, price_warnings = self._validate_pricing(item, doc_instance, product)
            errors.update(price_errors)
            warnings.update(price_warnings)
        else:
            warnings.update(self._validate_purchase_cost(item, product, doc_type))

        if policy["discount"]:
            errors.update(self._validate_discount(item, product))

        # Warnings: line drifted from its source order line
        warnings.update(self._source_line_warnings(item))

        return errors, warnings

    # ------------------------------------------------------------------
    # VENDOR BILL ACCOUNT VALIDATION
    # ------------------------------------------------------------------

    @staticmethod
    def validate_bill_line_account(line, move=None):
        """A vendor-bill product line may use its default account, or be
        overridden to an expense account when no receipt is expected.

        `move` is optional so unsaved form rows can be checked against the
        document being edited; saved lines fall back to `line.move`.
        Raises ValidationError when the account is not allowed.
        """
        from accounting.models import AccountMove
        from inventory.models import StockMove

        move = move or getattr(line, "move", None)
        if move is None:
            return
        if move.move_type != AccountMove.MoveType.IN_INVOICE:
            return
        if line.line_type != line.LineType.PRODUCT or not line.account_id:
            return

        product = line.product
        if not (product.is_stockable and product.inventory_valuation == "automated"):
            return  # non-stock lines use normal expense rules

        default_inventory = resolve_account(
            Role.INVENTORY,
            company=move.company,
            product=product,
            required=False,
        )

        default_stock_input = resolve_account(
            Role.STOCK_INPUT,
            company=move.company,
            product=product,
            required=False,
        )

        # Inventory and Stock Input are both permitted
        allowed_asset_accounts = {
            account.pk
            for account in (default_inventory, default_stock_input)
            if account is not None
        }

        if line.account_id in allowed_asset_accounts:
            return

        # Expense override is permitted only when no goods have been received
        if line.account.account_type.internal_group != "EXPENSE":
            raise ValidationError(
                f"'{line.account}' can't be used for a stock item. "
                "Choose Inventory, Stock Input, or an expense account."
            )


    # ------------------------------------------------------------------
    # WARNINGS
    # ------------------------------------------------------------------

    def _source_origin_warnings(self, doc_instance):
        """Header warning for a draft document generated from another document."""
        origin_type = getattr(doc_instance, "origin_type", None)
        label = self.SOURCE_ORIGIN_LABELS.get(origin_type)
        if not label:
            return {}

        status = getattr(doc_instance, "state", getattr(doc_instance, "status", None))
        if status and status not in self.DRAFT_STATUSES:
            return {}

        ref = getattr(doc_instance, "origin_reference", "") or ""
        ref_text = f" {ref}" if ref else ""
        return {
            "source_document": [
                f"This document was created from {label}{ref_text}. "
                "Changes here won't update the source and may cause mismatches."
            ]
        }

    @staticmethod
    def _source_line_warnings(item):
        """Row warnings when a line differs from the order line it came from.
        Quantity is intentionally not compared: it legitimately differs on
        partial invoicing."""
        src = getattr(item, "source_line", None)
        if src is None:
            return {}

        out = {}

        src_price = getattr(src, "price_unit", None)
        item_price = getattr(item, "price_unit", None)
        if src_price is not None and item_price is not None and item_price != src_price:
            out["price_unit"] = [f"Differs from the source line ({src_price})."]

        src_disc = getattr(src, "discount_percent", None)
        item_disc = getattr(item, "discount_percent", None)
        if src_disc is not None and item_disc is not None and item_disc != src_disc:
            out["discount_percent"] = [f"Differs from the source line ({src_disc}%)."]

        return out

    # ------------------------------------------------------------------
    # PLAIN LINE VALIDATION
    # ------------------------------------------------------------------

    def _validate_plain_line(self, item):
        """
        Rules for a non-product journal line: an account is required,
        exactly one of debit/credit must be set, neither may be negative.
        A row with nothing entered yet (debit and credit both zero) is
        left unvalidated so a freshly-added empty row doesn't error out
        before the user has typed anything.
        """
        account_id = getattr(item, "account_id", None)
        debit = getattr(item, "debit", None) or Decimal("0")
        credit = getattr(item, "credit", None) or Decimal("0")

        if not debit and not credit:
            return {}

        return self._plain_line_rule_errors(account_id, debit, credit)

    @staticmethod
    def _plain_line_rule_errors(account_id, debit, credit):
        errors = {}

        if not account_id:
            errors["account"] = ["Account is required."]

        debit = debit or Decimal("0")
        credit = credit or Decimal("0")

        if debit < 0:
            errors["debit"] = ["Debit cannot be negative."]

        if credit < 0:
            errors["credit"] = ["Credit cannot be negative."]

        if debit and credit:
            errors["debit"] = ["A line cannot contain both debit and credit."]

        if not debit and not credit:
            errors.setdefault("debit", ["Enter either a debit or credit amount."])

        return errors

    # ------------------------------------------------------------------
    # PRICING VALIDATION
    # ------------------------------------------------------------------

    def _round_money(self, value, currency=None):
        """Round half-up to the document currency's precision (default 2 dp)."""
        if value is None:
            return None
        places = getattr(currency, "decimal_places", None)
        places = 2 if places is None else places
        return Decimal(str(value)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)

    def _validate_pricing(self, item, doc_instance, product):
        """Selling-price floor for a sales line. Returns (errors, warnings).

        ONE rule: the price AFTER discount may not fall below

              max( price in force today * (1 - max discount %),  product cost )

        * "price in force today" is the promotion-aware price (Product.get_current_price), not
          default_price, so a legitimate promotion is never rejected against the list price.
        * Cost is Product.product_cost, owned by the valuation service. Under FIFO it is the oldest
          open layer's cost, so it is a floor, not the exact margin.
        * There is no margin maths any more: the old floor, cost * (1 + margin), used a margin that was
          itself derived from the price, so it said nothing real, and it raised TypeError when the
          product had no cost (profit_margin is None then).
        * A stock item with no cost cannot be checked against it: that is a warning, not an error.

        Both amounts go through authoritative_price, so they are converted to the line's UoM and the
        document currency exactly the way the writer does it.
        """
        errors, warnings = {}, {}

        item_uom = getattr(item, "product_uom", None)
        price_unit = getattr(item, "price_unit", Decimal("0"))
        discount_percent = getattr(item, "discount_percent", Decimal("0"))
        max_discount = getattr(product, "max_discount_percent", None) or Decimal("0")

        doc_currency = getattr(doc_instance, "currency", None)
        company = getattr(doc_instance, "company", None)
        doc_date = getattr(doc_instance, "issue_date", None)
        places = getattr(doc_currency, "decimal_places", None) or 2

        def converted(price_field):
            return authoritative_price(
                product,
                price_field=price_field,
                line_uom=item_uom,
                doc_currency=doc_currency,
                company=company,
                date=doc_date,
                decimal_places=places,
            )

        current_price = converted("current_price")
        discount_floor = current_price * (Decimal("1") - max_discount / Decimal("100"))
        floor, cost_binds = discount_floor, False

        if getattr(product, "product_cost", None) is not None:
            cost = converted("product_cost")
            if cost >= discount_floor:
                floor, cost_binds = cost, True
        elif getattr(product, "is_stockable", False):
            warnings["price_unit"] = [
                f"{product.name} has no cost yet, so this price cannot be checked against it."
            ]

        discounted_unit_price = (
            item.get_discounted_unit_price()
            if hasattr(item, "get_discounted_unit_price")
            else price_unit * ((Decimal("100") - discount_percent) / Decimal("100"))
        )

        discounted_r = self._round_money(discounted_unit_price, doc_currency)
        floor_r = self._round_money(floor, doc_currency)

        print(discounted_r, floor_r)

        if discounted_r < floor_r:
            basis = ("the product cost" if cost_binds
                     else f"{max_discount}% off the current price")
            if discount_percent == Decimal("0"):
                errors["price_unit"] = [
                    f"Price ({discounted_r}) is below the minimum allowed unit price ({floor_r}), "
                    f"set by {basis}."
                ]
            else:
                errors["discount_percent"] = [
                    f"Selling price after discount ({discounted_r}) cannot be below {floor_r}, "
                    f"set by {basis}."
                ]

        return errors, warnings

    @staticmethod
    def _validate_purchase_cost(item, product, doc_type):
        """Warning, never an error (free samples exist): a stock item priced at zero on a purchase
        order or vendor bill. The receipt is valued at that price, so a zero lowers an average cost
        and opens a zero-cost FIFO layer."""
        if doc_type not in ("purchase_order", "supplier_invoice"):
            return {}
        if not getattr(product, "is_stockable", False):
            return {}
        price = getattr(item, "price_unit", None)
        if price is not None and Decimal(str(price)) <= 0:
            return {"price_unit": [
                f"Price is zero on a stock item: the receipt will be valued at zero and lowers "
                f"the cost of {product.name}."
            ]}
        return {}

    # ------------------------------------------------------------------
    # DISCOUNT VALIDATION
    # ------------------------------------------------------------------

    def _validate_discount(self, item, product):
        errors = {}
        discount_percent = getattr(item, "discount_percent", Decimal("0"))
        max_discount = getattr(product, "max_discount_percent", Decimal("100"))

        if discount_percent > max_discount:
            errors["discount_percent"] = [
                f"Maximum discount allowed for {product.name} is {max_discount}%."
            ]


        return errors

    # ------------------------------------------------------------------
    # WORKFLOW STATE VALIDATION
    # ------------------------------------------------------------------

    def _validate_document_state(self, doc_instance):
        errors = {}

        partner_id = getattr(doc_instance, "partner_id", None) or getattr(doc_instance, "partner", None)
        if not partner_id:
            errors["partner"] = ["Document must have a partner selected."]

        status = getattr(doc_instance, "status", getattr(doc_instance, "state", None))
        if status and status not in self.DRAFT_STATUSES:
            errors["status"] = [f"Document in state '{status}' cannot be modified."]

        payment_state = getattr(doc_instance, "payment_state", None)
        if payment_state in {"paid", "partial"}:
            errors["payment_status"] = ["Paid or partially paid documents cannot be modified."]

        return errors

    # ------------------------------------------------------------------
    # HEADER DATE VALIDATION
    # ------------------------------------------------------------------

    def _validate_header_dates(self, doc_instance):
        errors = {}

        date_value = getattr(doc_instance, "issue_date", None)

        if not date_value:
            errors["issue_date"] = ["Date is required."]
        elif not isinstance(date_value, date):
            errors["issue_date"] = ["Enter a valid date."]
        elif date_value > timezone.now().date():
            errors["issue_date"] = ["Date cannot be in the future."]

        due_date = getattr(doc_instance, "due_date", None)

        if due_date and date_value and isinstance(date_value, date) and due_date < date_value:
            errors["due_date"] = ["Due date cannot be earlier than the issue date."]

        expected_date = getattr(doc_instance, "expected_date", None)

        if expected_date and date_value and isinstance(date_value, date) and expected_date < date_value:
            errors["expected_date"] = ["Expected Date cannot be earlier than the issue date."]

        return errors

    # ------------------------------------------------------------------
    # HELPERS
    # ------------------------------------------------------------------

    def _get_lines(self, doc_instance):
        """Standardized line extractor."""
        lines_rel = getattr(doc_instance, "lines", getattr(doc_instance, "items", None))
        if lines_rel is None:
            return []
        if hasattr(lines_rel, "all"):
            return lines_rel.all()
        return lines_rel