"""Per-document extra context. Each builder: fn(company, doc, items) -> dict.

Shared keys the base template reads: doc_title, doc_number, watermark (optional).
"""
from accounting.models import AccountMoveLine


def _totals(doc):
    """Full tax summary: total_untaxed, tax_groups [{tax, amount}], total_tax, total_gross."""
    return doc.tax_summary


MAX_LISTED = 4


def _connected(company, origin, *, picking_label=None, invoice_label=None, skip_move=None):
    """Pickings / invoices that share this document's reference (company-scoped).

    Matches StockPicking.origin and AccountMove.origin_reference against `origin`.
    """
    if not origin:
        return []
    from accounting.models import AccountMove
    from inventory.models import StockPicking

    groups = []
    if picking_label:
        groups.append((picking_label, StockPicking.objects.filter(company=company, origin=origin)))
    if invoice_label:
        moves = AccountMove.objects.filter(
            company=company, origin_reference=origin, move_type__in=AccountMove.INVOICE_TYPES)
        if skip_move:
            moves = moves.exclude(pk=skip_move)
        groups.append((invoice_label, moves))

    rows = []
    for label, qs in groups:
        names = [n or "Draft" for n in qs.order_by("pk").values_list("name", flat=True)]
        if not names:
            continue
        if len(names) > MAX_LISTED:
            names = names[:MAX_LISTED] + [f"+{len(names) - MAX_LISTED} more"]
        rows.append({"label": label, "items": names})
    return rows


def sales_order_context(company, doc, items):
    quote = doc.status in ("DRAFT", "SENT")
    return {
        "doc_title": "Quotation" if quote else "Sales Order",
        "doc_number": doc.order_number or "Draft",
        "connected": _connected(company, doc.order_number, picking_label="Delivery:", invoice_label="Invoice:"),
        "watermark": "CANCELLED" if doc.status == "CANCELLED" else ("DRAFT" if doc.status == "DRAFT" else ""),
        "totals": _totals(doc),
    }


def purchase_order_context(company, doc, items):
    rfq = doc.status in ("DRAFT", "SENT", "TO_APPROVE")
    return {
        "doc_title": "Request for Quotation" if rfq else "Purchase Order",
        "doc_number": doc.reference or "Draft",
        "connected": _connected(company, doc.reference, picking_label="Receipt:", invoice_label="Bill:"),
        "watermark": "CANCELLED" if doc.status == "CANCELLED" else ("DRAFT" if doc.status == "DRAFT" else ""),
        "totals": _totals(doc),
    }


def picking_context(company, doc, items):
    return {
        "doc_title": doc.picking_type.name,
        "doc_number": doc.name or "Draft",
        "connected": _connected(company, doc.origin, invoice_label="Invoice / Bill:"),
        "watermark": "CANCELLED" if doc.status == "CANCELLED" else ("DRAFT" if doc.status == "DRAFT" else ""),
    }


def _payment_history(doc):
    """Payments reconciled against this invoice's receivable/payable line(s)."""
    from accounting.models import AccountMoveLine

    rows = []
    lines = doc.lines.filter(line_type=AccountMoveLine.LineType.RECEIVABLE)
    sel = ("debit_line__move__journal", "credit_line__move__journal")
    for line in lines:
        partials = (list(line.matched_debit_ids.select_related(*sel))
                    + list(line.matched_credit_ids.select_related(*sel)))
        for p in partials:
            other = p.credit_line if p.debit_line_id == line.pk else p.debit_line
            if other.move_id == doc.pk:
                continue
            move = other.move
            rows.append({
                "date": move.issue_date,
                "method": move.journal,
                "ref": move.name or move.ref,
                "amount": p.amount,
            })
    rows.sort(key=lambda r: r["date"])
    return rows


def invoice_context(company, doc, items):
    vendor_side = doc.move_type in ("in_invoice", "in_refund")
    posted = doc.state == "posted"
    return {
        "doc_title": doc.get_move_type_display(),
        "doc_number": doc.name or "Draft",
        "party_heading": "Vendor:" if vendor_side else "Invoice To:",
        "connected": _connected(company, doc.origin_reference,
                                picking_label="Receipt:" if vendor_side else "Delivery:"),
        "show_paid": posted,
        "payments": _payment_history(doc) if posted else [],
        "watermark": {"draft": "DRAFT", "cancelled": "CANCELLED"}.get(doc.state, ""),
        "totals": _totals(doc),
    }


def journal_context(company, doc, items):
    debit, credit = doc.total_debit, doc.total_credit

    journal_lines = items.filter(line_type__in = (AccountMoveLine.LineType.RECEIVABLE, AccountMoveLine.LineType.TAX, AccountMoveLine.LineType.PLAIN)
        )




    return {
        "difference": debit - credit,
        "doc_title": "Journal Entry",
        "doc_number": doc.name or "Draft",
        "watermark": {"draft": "DRAFT", "cancelled": "CANCELLED"}.get(doc.state, ""),
        "total_debit": debit,
        "total_credit": credit,
        "journal_lines":journal_lines
    }


def _payment_allocations(doc):
    """Invoices/bills this payment was reconciled against (company currency), one row per document."""
    if not doc.account_move_id:
        return []

    sel = ("debit_line__move", "credit_line__move")
    by_move = {}
    for line in doc.account_move.lines.filter(account__allow_reconciliation=True):
        partials = (list(line.matched_debit_ids.select_related(*sel))
                    + list(line.matched_credit_ids.select_related(*sel)))
        for p in partials:
            other = p.credit_line if p.debit_line_id == line.pk else p.debit_line
            move = other.move
            if move.pk == doc.account_move_id:
                continue
            row = by_move.setdefault(move.pk, {"move": move, "amount": 0})
            row["amount"] += p.amount
    return sorted(by_move.values(), key=lambda r: (r["move"].issue_date, r["move"].pk))


def payment_context(company, doc, items):
    kind = doc.payment_type
    title = {"INCOMING": "Payment Receipt", "OUTGOING": "Payment Voucher"}.get(kind, "Internal Transfer")
    allocations = _payment_allocations(doc) if doc.state != "draft" else []
    applied = sum((r["amount"] for r in allocations), 0)
    posted = doc.state in ("posted", "reconciled")
    return {
        "doc_title": title,
        "doc_number": doc.payment_number or "Draft",
        "party_heading": "Received From:" if kind == "INCOMING" else "Paid To:",
        "amount_label": {"INCOMING": "Amount Received", "OUTGOING": "Amount Paid"}.get(kind, "Amount Transferred"),
        "sig_left": "Received by (authorised signature)" if kind == "INCOMING" else "Authorised by",
        "sig_right": "Paid by (name, signature, date)" if kind == "INCOMING" else "Received by (name, signature, date)",
        "watermark": {"draft": "DRAFT", "cancelled": "CANCELLED"}.get(doc.state, ""),
        "company_currency": company.currency,
        "foreign_currency": doc.currency_id != company.currency_id,
        "allocations": allocations,
        "applied_total": applied,
        "unallocated": doc.residual_amount if posted else None,
    }