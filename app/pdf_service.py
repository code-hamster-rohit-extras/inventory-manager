"""Generate Estimated Bill PDFs and shareable Inventory Snapshots (PDF, HTML, CSV)."""
from __future__ import annotations

import csv
import html
import io
from datetime import datetime
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .config import BILLS_DIR


def _money(val: Any) -> str:
    try:
        return f"Rs. {float(val or 0):,.2f}"
    except (ValueError, TypeError):
        return "Rs. 0.00"


def _qty(val: Any) -> str:
    try:
        f = float(val or 0)
        return str(int(f)) if f.is_integer() else f"{f:.2f}"
    except (ValueError, TypeError):
        return "0"


def generate_estimated_bill_pdf(bill: dict[str, Any], settings: dict[str, str], out_path: Path | None = None) -> Path:
    """Create a crisp A4 PDF explicitly titled ESTIMATED BILL and return its Path."""
    if out_path is None:
        rel = bill.get("pdf_rel_path") or f"{bill['bill_number']}.pdf"
        out_path = BILLS_DIR / rel
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"ESTIMATED BILL - {bill['bill_number']}",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "EstTitle",
        parent=styles["Heading1"],
        fontSize=18,
        leading=22,
        textColor=colors.HexColor("#0f172a"),
        alignment=1,
        spaceAfter=2,
    )
    biz_style = ParagraphStyle(
        "BizName",
        parent=styles["Heading2"],
        fontSize=12,
        leading=15,
        textColor=colors.HexColor("#0f766e"),
        alignment=1,
        spaceAfter=2,
    )
    sub_center = ParagraphStyle(
        "SubCenter",
        parent=styles["Normal"],
        fontSize=8.5,
        textColor=colors.HexColor("#475569"),
        alignment=1,
        spaceAfter=8,
    )
    normal_sm = ParagraphStyle("NormSm", parent=styles["Normal"], fontSize=8.5, leading=11)
    bold_sm = ParagraphStyle("BoldSm", parent=normal_sm, fontName="Helvetica-Bold")
    right_sm = ParagraphStyle("RightSm", parent=normal_sm, alignment=2)

    elements: list[Any] = []
    elements.append(Paragraph("ESTIMATED BILL", title_style))
    if bill.get("is_void"):
        elements.append(
            Paragraph(
                "<font color='#b91c1c'><b>*** VOIDED BILL ***</b></font>",
                ParagraphStyle("VoidTag", parent=sub_center, fontSize=10),
            )
        )
    elements.append(Paragraph(html.escape(settings.get("business_name") or "Medical Stock & Supply"), biz_style))
    contact_bits = [b for b in [settings.get("business_address", ""), settings.get("business_phone", "")] if b]
    if contact_bits:
        elements.append(Paragraph(html.escape(" | ".join(contact_bits)), sub_center))
    else:
        elements.append(Spacer(1, 4))

    # Meta header box: Party / Doctor / Bill info
    party_html = (
        f"<b>From Party:</b><br/>{html.escape(bill.get('party_name', ''))}"
        + (f"<br/>Ph: {html.escape(bill['party_phone'])}" if bill.get("party_phone") else "")
    )
    doc_html = (
        f"<b>To Doctor (For Payment):</b><br/>{html.escape(bill.get('doctor_name', ''))}"
        + (f"<br/>{html.escape(bill['doctor_clinic'])}" if bill.get("doctor_clinic") else "")
        + (f"<br/>Ph: {html.escape(bill['doctor_phone'])}" if bill.get("doctor_phone") else "")
    )
    meta_html = (
        f"<b>Bill No.:</b> {html.escape(bill['bill_number'])}<br/>"
        f"<b>Date:</b> {html.escape(bill['bill_date'])}<br/>"
        f"<b>Status:</b> {html.escape(bill['payment_status'])}"
    )
    info_tbl = Table(
        [[Paragraph(party_html, normal_sm), Paragraph(doc_html, normal_sm), Paragraph(meta_html, normal_sm)]],
        colWidths=[60 * mm, 70 * mm, 52 * mm],
    )
    info_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#cbd5e1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    elements.append(info_tbl)
    elements.append(Spacer(1, 8))

    # Line items table
    headers = ["#", "Product", "Batch", "Expiry", "Qty", "Rate", "Disc%", "GST%", "Amount"]
    table_data: list[list[Any]] = [headers]
    for idx, it in enumerate(bill.get("items") or [], start=1):
        table_data.append(
            [
                str(idx),
                Paragraph(html.escape(it["product_name_snapshot"]), normal_sm),
                it.get("batch_no_snapshot") or "-",
                it.get("expiry_snapshot") or "-",
                _qty(it["qty"]),
                f"{float(it['rate'] or 0):,.2f}",
                f"{float(it['discount_pct'] or 0):g}",
                f"{float(it['gst_pct'] or 0):g}",
                f"{float(it['line_total'] or 0):,.2f}",
            ]
        )

    item_tbl = Table(
        table_data,
        colWidths=[9 * mm, 63 * mm, 21 * mm, 18 * mm, 13 * mm, 17 * mm, 11 * mm, 11 * mm, 19 * mm],
        repeatRows=1,
    )
    item_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f766e")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (4, 0), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elements.append(item_tbl)
    elements.append(Spacer(1, 8))

    # Totals summary
    totals_rows = [
        ["Subtotal", _money(bill["subtotal"])],
        ["Discount", f"- {_money(bill['discount_total'])}"],
        ["Tax / GST", _money(bill["tax_total"])],
        ["Net Payable", _money(bill["net_total"])],
        ["Amount Paid", _money(bill["amount_paid"])],
        ["Balance Due", _money(bill["balance_due"])],
    ]
    totals_tbl = Table(totals_rows, colWidths=[38 * mm, 36 * mm], hAlign="RIGHT")
    totals_tbl.setStyle(
        TableStyle(
            [
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("LINEABOVE", (0, 3), (-1, 3), 0.8, colors.HexColor("#0f172a")),
                ("FONTNAME", (0, 3), (-1, 3), "Helvetica-Bold"),
                ("FONTNAME", (0, 5), (-1, 5), "Helvetica-Bold"),
                ("BACKGROUND", (0, 3), (-1, 3), colors.HexColor("#ecfdf5")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    elements.append(totals_tbl)

    if bill.get("notes"):
        elements.append(Spacer(1, 8))
        elements.append(Paragraph(f"<b>Notes:</b> {html.escape(bill['notes'])}", normal_sm))

    elements.append(Spacer(1, 14))
    footer_note = settings.get("payment_footer") or "This is an Estimated Bill issued for payment settlement."
    elements.append(Paragraph(html.escape(footer_note), sub_center))
    elements.append(Paragraph(f"Generated on {datetime.now().strftime('%Y-%m-%d %H:%M')}", right_sm))

    doc.build(elements)
    return out_path


def generate_inventory_snapshot_pdf(
    groups: list[dict[str, Any]], settings: dict[str, str], party_label: str = "All Parties"
) -> bytes:
    """Return landscape PDF bytes of the live Product -> Lot inventory snapshot."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title="Inventory Snapshot",
    )
    styles = getSampleStyleSheet()
    elements: list[Any] = [
        Paragraph(
            f"<b>{html.escape(settings.get('business_name') or 'Medical Stock & Supply')} — Inventory Snapshot</b>",
            ParagraphStyle("SnapTitle", parent=styles["Heading1"], fontSize=14, textColor=colors.HexColor("#0f766e")),
        ),
        Paragraph(
            f"Scope: {html.escape(party_label)} &nbsp;|&nbsp; Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')} "
            f"&nbsp;|&nbsp; Products: {len(groups)}",
            ParagraphStyle("SnapSub", parent=styles["Normal"], fontSize=8.5, textColor=colors.HexColor("#475569"), spaceAfter=8),
        ),
    ]

    headers = ["Product / Variant", "Party", "Batch", "Expiry", "Status", "Buy Rate", "MRP", "Avail Qty", "Origin (Company / Bill / Date)"]
    rows: list[list[Any]] = [headers]
    style_cmds: list[Any] = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#cbd5e1")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (5, 1), (7, -1), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    row_idx = 1
    for grp in groups:
        heading = f"{grp['canonical_name']}  ({grp['variant_count']} lot(s), Total: {_qty(grp['total_available_qty'])})"
        rows.append([heading, "", "", "", "", "", "", _qty(grp["total_available_qty"]), ""])
        style_cmds.extend(
            [
                ("SPAN", (0, row_idx), (6, row_idx)),
                ("BACKGROUND", (0, row_idx), (-1, row_idx), colors.HexColor("#e2e8f0")),
                ("FONTNAME", (0, row_idx), (-1, row_idx), "Helvetica-Bold"),
            ]
        )
        row_idx += 1
        for lot in grp["lots"]:
            origin = " / ".join(
                x for x in [lot["company_name"] or "-", lot["source_bill_no"] or f"Doc#{lot['source_doc_id']}", lot["source_bill_date"] or ""] if x
            )
            rows.append(
                [
                    "   • Lot #" + str(lot["lot_id"]),
                    lot["party_name"],
                    lot["batch_no"] or "-",
                    lot["expiry_norm"] or lot["expiry_raw"] or "-",
                    lot["expiry_status"],
                    f"{lot['purchase_rate']:,.2f}",
                    f"{lot['mrp']:,.2f}",
                    _qty(lot["available_qty"]),
                    origin,
                ]
            )
            row_idx += 1

    tbl = Table(
        rows,
        colWidths=[58 * mm, 32 * mm, 24 * mm, 19 * mm, 21 * mm, 20 * mm, 20 * mm, 18 * mm, 64 * mm],
        repeatRows=1,
    )
    tbl.setStyle(TableStyle(style_cmds))
    elements.append(tbl)
    doc.build(elements)
    return buf.getvalue()


def generate_inventory_snapshot_html(
    groups: list[dict[str, Any]], settings: dict[str, str], party_label: str = "All Parties"
) -> str:
    """Self-contained shareable HTML snapshot that renders cleanly on any phone browser."""
    total_units = sum(float(g["total_available_qty"]) for g in groups)
    total_value = sum(float(g["total_stock_value"]) for g in groups)
    blocks: list[str] = []
    for grp in groups:
        lot_rows = []
        for l in grp["lots"]:
            origin = html.escape(
                f"{l['company_name'] or '-'} | {l['source_bill_no'] or 'Doc#' + str(l['source_doc_id'])} | {l['source_bill_date'] or '-'}"
            )
            status_cls = l["expiry_status"].lower()
            lot_rows.append(
                f"""<tr>
                    <td>{html.escape(l['party_name'])}</td>
                    <td>{html.escape(l['batch_no'] or '-')}</td>
                    <td>{html.escape(l['expiry_norm'] or l['expiry_raw'] or '-')}</td>
                    <td><span class="badge {status_cls}">{html.escape(l['expiry_status'])}</span></td>
                    <td class="num">Rs. {l['purchase_rate']:,.2f}</td>
                    <td class="num">Rs. {l['mrp']:,.2f}</td>
                    <td class="num"><strong>{_qty(l['available_qty'])}</strong></td>
                    <td class="muted">{origin}</td>
                </tr>"""
            )
        blocks.append(
            f"""<section class="product-card">
                <div class="product-head">
                    <div><strong>{html.escape(grp['canonical_name'])}</strong>
                    <span class="muted"> {html.escape(grp['manufacturer'] or '')}</span></div>
                    <div><span class="pill">{grp['variant_count']} lot(s)</span>
                    <span class="pill teal">Total: {_qty(grp['total_available_qty'])}</span></div>
                </div>
                <div class="tbl-wrap"><table>
                    <thead><tr><th>Party</th><th>Batch</th><th>Expiry</th><th>Status</th><th class="num">Buy Rate</th><th class="num">MRP</th><th class="num">Qty</th><th>Origin (Company | Bill | Date)</th></tr></thead>
                    <tbody>{''.join(lot_rows)}</tbody>
                </table></div>
            </section>"""
        )

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Inventory Snapshot — {html.escape(settings.get('business_name') or 'Inventory')}</title>
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f1f5f9;color:#0f172a;margin:0;padding:16px}}
.wrap{{max-width:1050px;margin:0 auto}}
header{{background:#0f766e;color:#fff;padding:16px 20px;border-radius:12px;margin-bottom:14px}}
header h1{{margin:0 0 4px;font-size:20px}}
.meta{{font-size:13px;opacity:.92}}
.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:14px}}
.stat{{background:#fff;padding:12px;border-radius:10px;border:1px solid #e2e8f0}}
.stat small{{color:#64748b;display:block;font-size:11px;text-transform:uppercase}}
.stat strong{{font-size:18px}}
.product-card{{background:#fff;border:1px solid #cbd5e1;border-radius:10px;margin-bottom:12px;overflow:hidden}}
.product-head{{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;padding:10px 14px;background:#f8fafc;border-bottom:1px solid #e2e8f0}}
.tbl-wrap{{overflow-x:auto}}
table{{width:100%;border-collapse:collapse;font-size:12.5px}}
th,td{{padding:7px 10px;border-bottom:1px solid #f1f5f9;text-align:left;white-space:nowrap}}
th{{color:#475569;font-size:11px;text-transform:uppercase}}
.num{{text-align:right}}
.muted{{color:#64748b;font-size:11.5px}}
.pill{{background:#e2e8f0;padding:2px 8px;border-radius:99px;font-size:11px;font-weight:600;margin-left:4px}}
.pill.teal{{background:#ccfbf1;color:#115e59}}
.badge{{padding:2px 6px;border-radius:4px;font-size:10px;font-weight:700}}
.badge.ok{{background:#dcfce7;color:#166534}}
.badge.near_expiry{{background:#fef3c7;color:#92400e}}
.badge.expired{{background:#fee2e2;color:#991b1b}}
.badge.unknown{{background:#e2e8f0;color:#475569}}
@media print{{body{{background:#fff;padding:0}}.product-card{{break-inside:avoid}}}}
</style></head>
<body><div class="wrap">
<header><h1>{html.escape(settings.get('business_name') or 'Medical Stock & Supply')} — Inventory Snapshot</h1>
<div class="meta">Scope: {html.escape(party_label)} &bull; Read-only snapshot generated {datetime.now().strftime('%Y-%m-%d %H:%M')}</div></header>
<div class="stats">
  <div class="stat"><small>Products</small><strong>{len(groups)}</strong></div>
  <div class="stat"><small>Total Available Units</small><strong>{_qty(total_units)}</strong></div>
  <div class="stat"><small>Stock Value (at Buy Rate)</small><strong>Rs. {total_value:,.2f}</strong></div>
</div>
{''.join(blocks) or '<p>No stock available.</p>'}
</div></body></html>"""


def generate_inventory_csv(groups: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Product", "Manufacturer", "Lot ID", "Party", "Batch", "Expiry",
            "Expiry Status", "Purchase Rate", "MRP", "Sale Rate", "Available Qty",
            "Initial Qty", "Free Qty", "Origin Company", "Source Bill No", "Source Bill Date", "Entry Mode",
        ]
    )
    for grp in groups:
        for l in grp["lots"]:
            writer.writerow(
                [
                    grp["canonical_name"], grp["manufacturer"], l["lot_id"], l["party_name"],
                    l["batch_no"], l["expiry_norm"] or l["expiry_raw"], l["expiry_status"],
                    l["purchase_rate"], l["mrp"], l["sale_rate"], l["available_qty"],
                    l["initial_qty"], l["free_qty"], l["company_name"],
                    l["source_bill_no"], l["source_bill_date"], l["source_entry_mode"],
                ]
            )
    return buf.getvalue()


def generate_sale_register_csv(bills: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Bill Number", "Title", "Date", "Party", "Doctor", "Clinic",
            "Items", "Subtotal", "Discount", "Tax", "Net Total", "Paid", "Balance Due", "Status",
        ]
    )
    for b in bills:
        writer.writerow(
            [
                b["bill_number"], b["bill_title"], b["bill_date"], b["party_name"],
                b["doctor_name"], b.get("doctor_clinic", ""), b.get("item_count", 0),
                b["subtotal"], b["discount_total"], b["tax_total"], b["net_total"],
                b["amount_paid"], b["balance_due"], b["payment_status"],
            ]
        )
    return buf.getvalue()
