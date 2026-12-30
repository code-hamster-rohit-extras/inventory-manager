"""The Estimated Bill as an A4 PDF."""
from __future__ import annotations

from typing import Any

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Spacer, Table, TableStyle

from ..domain.values import money_text, qty_text, rupees
from .pdf import (
    HIGHLIGHT,
    INK,
    LINE,
    MUTED,
    RED,
    SECTION,
    SHADE,
    SLATE,
    TEAL,
    build,
    day_text,
    escape,
    expiry_text,
    paragraph,
    style,
    table,
)

_TITLE = style(17, fontName="Helvetica-Bold", alignment=1, spaceAfter=2)
_BUSINESS = style(11.5, fontName="Helvetica-Bold", alignment=1, textColor=TEAL, spaceAfter=2)
_CENTERED = style(8.5, alignment=1, textColor=MUTED, spaceAfter=7)
_TOTAL = style(8.5)
_TOTAL_AMOUNT = style(8.5, alignment=2)

Bill = dict[str, Any]


def bill_pdf(bill: Bill, settings: dict[str, str]) -> bytes:
    elements = [
        *_heading(bill, settings),
        _parties(bill),
        Spacer(1, 7),
        _items(bill),
        Spacer(1, 7),
        KeepTogether(_totals(bill)),
        *_gst(bill),
        *_credit_notes(bill),
        *_payments(bill),
    ]
    if bill.get("notes"):
        elements += [Spacer(1, 7), paragraph(f"<b>Notes:</b> {escape(bill['notes'], 4000)}")]
    footer = settings.get("payment_footer") or "This is an Estimated Bill issued for payment settlement."
    elements += [Spacer(1, 12), paragraph(escape(footer, 4000), _CENTERED)]
    return build(elements, f"Estimated Bill {bill['bill_number']}", A4, watermark="VOID" if bill.get("is_void") else "")


def _heading(bill: Bill, settings: dict[str, str]) -> list[Any]:
    details = [settings.get("business_address"), settings.get("business_phone")]
    details += [f"{label}: {settings[key]}" for key, label in (("business_gstin", "GSTIN"), ("business_dl_no", "DL No")) if settings.get(key)]
    heading = [paragraph("ESTIMATED BILL", _TITLE)]
    if bill.get("is_void"):
        reason = f"<br/>{escape(bill['void_reason'])}" if bill.get("void_reason") else ""
        heading.append(paragraph(f"<font color='#b91c1c'><b>THIS BILL HAS BEEN VOIDED</b>{reason}</font>", _CENTERED))
    heading.append(paragraph(escape(settings.get("business_name") or "Medical Stock & Supply"), _BUSINESS))
    heading.append(paragraph(" | ".join(escape(text) for text in details if text) or "&nbsp;", _CENTERED))
    return heading


def _parties(bill: Bill) -> Table:
    def contact(title: str, prefix: str) -> str:
        lines = [f"<b>{title}</b>", f"<b>{escape(bill.get(f'{prefix}_name'), 150)}</b>"]
        fields = (("clinic", ""), ("address", ""), ("phone", "Ph: "), ("gstin", "GSTIN: "), ("dl_no", "DL No: "))
        lines += [f"{label}{escape(bill[f'{prefix}_{key}'], 200)}" for key, label in fields if bill.get(f"{prefix}_{key}")]
        return "<br/>".join(lines)

    lines = [f"<b>Bill No.:</b> {escape(bill['bill_number'])}"]
    if bill.get("renumbered_from"):
        lines.append(f"(first shown as {escape(bill['renumbered_from'])})")
    lines += [f"<b>Date:</b> {day_text(bill.get('bill_date'))}", f"<b>Status:</b> {escape(bill.get('payment_status'))}"]
    if int(bill.get("revision_no") or 1) > 1:
        lines.append(f"<b>Revision:</b> {int(bill['revision_no'])}")
    box = Table(
        [[paragraph(text) for text in (contact("From Stockist:", "stockist"), contact("To Party (For Payment):", "party"), "<br/>".join(lines))]],
        colWidths=[62 * mm, 74 * mm, 52 * mm],
    )
    box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), SHADE),
        ("GRID", (0, 0), (-1, -1), 0.5, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return box


def _items(bill: Bill) -> Table:
    rows = []
    for number, item in enumerate(bill.get("items") or [], start=1):
        name = escape(item.get("product_name_snapshot"))
        small = [f"HSN: {escape(item['hsn_snapshot'], 40)}"] if item.get("hsn_snapshot") else []
        small += [escape(item["pack_snapshot"], 60)] if item.get("pack_snapshot") else []
        if small:
            name += f"<br/><font size='6.5' color='#64748b'>{' | '.join(small)}</font>"
        rows.append([
            number, name, escape(item.get("batch_no_snapshot") or "-", 60), expiry_text(item.get("expiry_snapshot")),
            qty_text(item.get("qty")), qty_text(item.get("bonus_pct")), money_text(item.get("mrp_snapshot")), money_text(item.get("ptr")),
            qty_text(item.get("discount_pct")), qty_text(item.get("gst_pct")), money_text(item.get("line_total")),
        ])
    head = ["#", "Product", "Batch", "Expiry", "Qty", "Bon %", "MRP", "PTR", "Disc %", "GST %", "Amount"]
    return table(head, rows, [7, 46, 19, 14, 13, 11, 17, 17, 11, 12, 21], numbers=(4, 5, 6, 7, 8, 9, 10))


def _totals(bill: Bill) -> Table:
    rows = [("Subtotal (Qty x PTR)", rupees(bill.get("subtotal")))]
    rows += [(label, f"- {rupees(bill[key])}") for key, label in (("bonus_total", "Bonus"), ("discount_total", "Discount")) if bill.get(key)]
    rows.append(("Tax / GST", rupees(bill.get("tax_total"))))
    net_row = len(rows)
    rows.append(("<b>Net total</b>", f"<b>{rupees(bill.get('net_total'))}</b>"))
    if bill.get("credit_total"):
        rows += [("Less: credit notes", f"- {rupees(bill['credit_total'])}"), ("Payable", rupees(bill.get("effective_net")))]
    rows.append(("Paid", rupees(bill.get("amount_paid"))))
    label, due = ("Refund due to party", bill["refund_due"]) if bill.get("refund_due") else ("Balance due", bill.get("balance_due"))
    rows.append((f"<b>{label}</b>", f"<b>{rupees(due)}</b>"))
    box = Table(
        [[paragraph(label, _TOTAL), paragraph(amount, _TOTAL_AMOUNT)] for label, amount in rows], colWidths=[44 * mm, 40 * mm], hAlign="RIGHT",
    )
    box.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, LINE),
        ("LINEABOVE", (0, net_row), (-1, net_row), 0.8, INK),
        ("BACKGROUND", (0, net_row), (-1, net_row), HIGHLIGHT),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
    ]))
    return box


def _gst(bill: Bill) -> list[Any]:
    summary = bill.get("gst_summary") or []
    if not summary:
        return []
    between_states = bill.get("tax_mode") == "INTER"
    taxes = (("igst", "IGST"),) if between_states else (("cgst", "CGST"), ("sgst", "SGST"))
    rows = [
        [f"{qty_text(row['gst_pct'])}%", *(rupees(row[key]) for key in ("taxable", *(key for key, _ in taxes), "total_tax"))] for row in summary
    ]
    head = ["GST rate", "Taxable value", *(label for _, label in taxes), "Total tax"]
    widths = [28, *[160 / (len(head) - 1)] * (len(head) - 1)]
    title = f"GST breakup ({'IGST, between states' if between_states else 'CGST + SGST, within the state'})"
    return [paragraph(title, SECTION), table(head, rows, widths, numbers=tuple(range(1, len(head))), color=SLATE)]


def _credit_notes(bill: Bill) -> list[Any]:
    rows = []
    for note in bill.get("credit_notes") or []:
        first = [escape(note.get("cn_number")), day_text(note.get("date"))]
        for item in note.get("items") or []:
            text = f"{escape(item.get('product_name'))} <font color='#64748b'>({escape(item.get('condition')).lower()})</font>"
            rows.append([*first, text, qty_text(item.get("qty")), rupees(item.get("credit_amount"))])
            first = ["", ""]
        rows.append([*first, f"<i>{escape(note.get('reason') or 'Total')}</i>", "", f"<b>{rupees(note.get('amount'))}</b>"])
    if not rows:
        return []
    head = ["Credit note", "Date", "Returned goods", "Qty", "Credit"]
    return [paragraph("Credit notes (goods returned)", SECTION), table(head, rows, [28, 20, 98, 14, 28], numbers=(3, 4), color=RED)]


def _payments(bill: Bill) -> list[Any]:
    rows = []
    for number, entry in enumerate(bill.get("payments") or [], start=1):
        details = " - ".join(escape(entry[key]) for key in ("reference", "note") if entry.get(key))
        rows.append([
            number, day_text(entry.get("date")), escape(entry.get("method") or "-", 60), details or "-",
            rupees(entry.get("amount")), rupees(entry.get("running_due")),
        ])
    if not rows:
        return []
    head = ["#", "Date", "Method", "Reference / note", "Amount", "Balance"]
    return [paragraph("Payments", SECTION), table(head, rows, [8, 20, 24, 80, 28, 28], numbers=(4, 5), color=SLATE)]
