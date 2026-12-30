"""Generate Estimated Bill PDFs (with Bonus%, MRP, PTR, Rev#, Payment Ledger) and Inventory Snapshots."""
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
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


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


def generate_estimated_bill_pdf(bill: dict[str, Any], settings: dict[str, str], out_path: Path) -> Path:
    """Create a crisp A4 PDF explicitly titled ESTIMATED BILL and return its Path."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=A4,
        leftMargin=11 * mm,
        rightMargin=11 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title=f"ESTIMATED BILL - {bill['bill_number']}",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "EstTitle", parent=styles["Heading1"], fontSize=17, leading=21,
        textColor=colors.HexColor("#0f172a"), alignment=1, spaceAfter=2,
    )
    biz_style = ParagraphStyle(
        "BizName", parent=styles["Heading2"], fontSize=11.5, leading=14,
        textColor=colors.HexColor("#0f766e"), alignment=1, spaceAfter=2,
    )
    sub_center = ParagraphStyle(
        "SubCenter", parent=styles["Normal"], fontSize=8.5,
        textColor=colors.HexColor("#475569"), alignment=1, spaceAfter=7,
    )
    normal_sm = ParagraphStyle("NormSm", parent=styles["Normal"], fontSize=8, leading=10.5)
    sec_heading = ParagraphStyle(
        "SecHead", parent=styles["Heading3"], fontSize=9.5, leading=12,
        textColor=colors.HexColor("#0f172a"), spaceBefore=8, spaceAfter=4,
    )
    right_sm = ParagraphStyle("RightSm", parent=normal_sm, alignment=2)

    elements: list[Any] = []
    elements.append(Paragraph("ESTIMATED BILL", title_style))
    if bill.get("is_void"):
        elements.append(Paragraph("<font color='#b91c1c'><b>*** VOIDED BILL ***</b></font>", sub_center))
    elements.append(Paragraph(html.escape(settings.get("business_name") or "Medical Stock & Supply"), biz_style))
    contact_bits = [b for b in [settings.get("business_address", ""), settings.get("business_phone", "")] if b]
    reg_bits = [
        f"GSTIN: {settings['business_gstin']}" if settings.get("business_gstin") else "",
        f"DL No: {settings['business_dl_no']}" if settings.get("business_dl_no") else "",
    ]
    header_line = " | ".join(x for x in [*contact_bits, *reg_bits] if x)
    elements.append(Paragraph(html.escape(header_line) if header_line else "&nbsp;", sub_center))

    # Meta header box: From Stockist / To Party / Bill Info
    stk_html = (
        f"<b>From Stockist:</b><br/>{html.escape(bill.get('stockist_name', ''))}"
        + (f"<br/>Ph: {html.escape(bill['stockist_phone'])}" if bill.get("stockist_phone") else "")
        + (f"<br/>GSTIN: {html.escape(bill['stockist_gstin'])}" if bill.get("stockist_gstin") else "")
        + (f"<br/>DL No: {html.escape(bill['stockist_dl_no'])}" if bill.get("stockist_dl_no") else "")
    )
    pty_html = (
        f"<b>To Party (For Payment):</b><br/>{html.escape(bill.get('party_name', ''))}"
        + (f"<br/>{html.escape(bill['party_clinic'])}" if bill.get("party_clinic") else "")
        + (f"<br/>Ph: {html.escape(bill['party_phone'])}" if bill.get("party_phone") else "")
        + (f"<br/>GSTIN: {html.escape(bill['party_gstin'])}" if bill.get("party_gstin") else "")
        + (f"<br/>DL No: {html.escape(bill['party_dl_no'])}" if bill.get("party_dl_no") else "")
    )
    rev_no = int(bill.get("revision_no") or 1)
    rev_line = f"<br/><b>Revision:</b> Rev #{rev_no}" if rev_no > 1 else ""
    meta_html = (
        f"<b>Bill No.:</b> {html.escape(bill['bill_number'])}<br/>"
        f"<b>Date:</b> {html.escape(bill['bill_date'])}<br/>"
        f"<b>Status:</b> {html.escape(bill['payment_status'])}{rev_line}"
    )
    info_tbl = Table(
        [[Paragraph(stk_html, normal_sm), Paragraph(pty_html, normal_sm), Paragraph(meta_html, normal_sm)]],
        colWidths=[62 * mm, 74 * mm, 52 * mm],
    )
    info_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#cbd5e1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(info_tbl)
    elements.append(Spacer(1, 7))

    # Line items table: Product | Batch | Expiry | Qty | Bonus% | MRP | PTR | Disc% | GST% | Amount
    headers = ["#", "Product", "Batch", "Exp", "Qty", "Bon%", "MRP", "PTR", "Disc%", "GST%", "Amount"]
    table_data: list[list[Any]] = [headers]
    for idx, it in enumerate(bill.get("items") or [], start=1):
        ptr_val = float(it.get("ptr", it.get("rate", 0)) or 0)
        mrp_val = float(it.get("mrp_snapshot") or 0)
        bon_val = float(it.get("bonus_pct") or 0)
        pname_html = html.escape(it["product_name_snapshot"])
        meta_sub = " | ".join(x for x in [
            f"HSN: {html.escape(it['hsn_snapshot'])}" if it.get("hsn_snapshot") else "",
            html.escape(it["pack_snapshot"]) if it.get("pack_snapshot") else "",
        ] if x)
        if meta_sub:
            pname_html += f"<br/><font size='6.5' color='#64748b'>{meta_sub}</font>"
        table_data.append(
            [
                str(idx),
                Paragraph(pname_html, normal_sm),
                it.get("batch_no_snapshot") or "-",
                it.get("expiry_snapshot") or "-",
                _qty(it["qty"]),
                f"{bon_val:g}%",
                f"{mrp_val:,.2f}",
                f"{ptr_val:,.2f}",
                f"{float(it.get('discount_pct') or 0):g}",
                f"{float(it.get('gst_pct') or 0):g}",
                f"{float(it.get('line_total') or 0):,.2f}",
            ]
        )

    item_tbl = Table(
        table_data,
        colWidths=[7 * mm, 49 * mm, 18 * mm, 15 * mm, 11 * mm, 12 * mm, 16 * mm, 16 * mm, 12 * mm, 12 * mm, 20 * mm],
        repeatRows=1,
    )
    item_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f766e")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.4),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (4, 0), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("TOPPADDING", (0, 0), (-1, -1), 4.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
                ("LEFTPADDING", (0, 0), (-1, -1), 3.5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3.5),
            ]
        )
    )
    elements.append(item_tbl)
    elements.append(Spacer(1, 7))

    # Totals summary including Bonus & Credit Notes
    bonus_total = float(bill.get("bonus_total") or 0)
    credit_total = float(bill.get("credit_total") or 0)
    totals_rows = [
        ["Subtotal (Qty × PTR)", _money(bill["subtotal"])],
        ["Bonus Adjustment", f"- {_money(bonus_total)}"],
        ["Discount", f"- {_money(bill['discount_total'])}"],
        ["Tax / GST", _money(bill["tax_total"])],
        ["Net Total", _money(bill["net_total"])],
    ]
    if credit_total > 0:
        totals_rows.append(["Less: Credit Notes", f"- {_money(credit_total)}"])
        totals_rows.append(["Adjusted Payable", _money(max(float(bill["net_total"]) - credit_total, 0.0))])
    totals_rows.append(["Total Paid", _money(bill["amount_paid"])])
    totals_rows.append(["Balance Due", _money(bill["balance_due"])])
    totals_tbl = Table(totals_rows, colWidths=[44 * mm, 36 * mm], hAlign="RIGHT")
    last_idx = len(totals_rows) - 1
    totals_tbl.setStyle(
        TableStyle(
            [
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("LINEABOVE", (0, 4), (-1, 4), 0.8, colors.HexColor("#0f172a")),
                ("FONTNAME", (0, 4), (-1, 4), "Helvetica-Bold"),
                ("FONTNAME", (0, last_idx), (-1, last_idx), "Helvetica-Bold"),
                ("BACKGROUND", (0, 4), (-1, 4), colors.HexColor("#ecfdf5")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(totals_tbl)

    # GST Tax Breakup table (CGST+SGST or IGST)
    gst_summary = bill.get("gst_summary") or []
    if gst_summary:
        tax_mode = bill.get("tax_mode", "INTRA")
        elements.append(Paragraph(f"GST Breakup ({'IGST Inter-State' if tax_mode == 'INTER' else 'CGST + SGST Intra-State'})", sec_heading))
        if tax_mode == "INTER":
            g_rows: list[list[Any]] = [["GST %", "Taxable Value", "IGST", "Total Tax"]]
            for g in gst_summary:
                g_rows.append([f"{g['gst_pct']:g}%", _money(g["taxable"]), _money(g["igst"]), _money(g["total_tax"])])
            g_tbl = Table(g_rows, colWidths=[28 * mm, 54 * mm, 53 * mm, 53 * mm])
        else:
            g_rows = [["GST %", "Taxable Value", "CGST", "SGST", "Total Tax"]]
            for g in gst_summary:
                g_rows.append([f"{g['gst_pct']:g}%", _money(g["taxable"]), _money(g["cgst"]), _money(g["sgst"]), _money(g["total_tax"])])
            g_tbl = Table(g_rows, colWidths=[24 * mm, 44 * mm, 40 * mm, 40 * mm, 40 * mm])
        g_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                    ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                    ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#cbd5e1")),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        elements.append(g_tbl)

    # Credit Notes / Sale Returns
    credit_notes = bill.get("credit_notes") or []
    if credit_notes:
        elements.append(Paragraph("Credit Notes / Sale Returns", sec_heading))
        c_rows: list[list[Any]] = [["CN No.", "Date", "Items & Reason", "Credit Amt"]]
        for cn in credit_notes:
            desc = "; ".join(f"{it['product_name']} x{_qty(it['qty'])} ({it['condition']})" for it in cn.get("items") or [])
            if cn.get("reason"):
                desc += f" — {cn['reason']}"
            c_rows.append([cn.get("cn_number", "-"), cn.get("date", "-"), Paragraph(html.escape(desc), normal_sm), _money(cn.get("amount", 0))])
        c_tbl = Table(c_rows, colWidths=[28 * mm, 22 * mm, 110 * mm, 28 * mm], repeatRows=1)
        c_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#991b1b")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                    ("ALIGN", (3, 0), (3, -1), "RIGHT"),
                    ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#cbd5e1")),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        elements.append(c_tbl)

    # Installment Payment Ledger (shown when any payments recorded)
    payments = bill.get("payments") or []
    if payments:
        elements.append(Paragraph("Payment Ledger (Installments)", sec_heading))
        p_rows: list[list[Any]] = [["#", "Date", "Method", "Reference / Note", "Amount", "Running Due"]]
        for p in payments:
            ref_txt = " — ".join(x for x in [p.get("reference", ""), p.get("note", "")] if x) or "-"
            p_rows.append(
                [
                    str(p.get("payment_id", "")),
                    p.get("date", "-"),
                    p.get("method", "-"),
                    Paragraph(html.escape(ref_txt), normal_sm),
                    _money(p.get("amount", 0)),
                    _money(p.get("running_due", 0)),
                ]
            )
        p_tbl = Table(p_rows, colWidths=[10 * mm, 22 * mm, 24 * mm, 78 * mm, 27 * mm, 27 * mm], repeatRows=1)
        p_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#334155")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                    ("ALIGN", (4, 0), (5, -1), "RIGHT"),
                    ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#cbd5e1")),
                    ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                ]
            )
        )
        elements.append(p_tbl)

    if bill.get("notes"):
        elements.append(Spacer(1, 7))
        elements.append(Paragraph(f"<b>Notes:</b> {html.escape(bill['notes'])}", normal_sm))

    elements.append(Spacer(1, 12))
    footer_note = settings.get("payment_footer") or "This is an Estimated Bill issued for payment settlement."
    elements.append(Paragraph(html.escape(footer_note), sub_center))
    elements.append(Paragraph(f"Generated on {datetime.now().strftime('%Y-%m-%d %H:%M')}", right_sm))

    doc.build(elements)
    return out_path


def generate_inventory_snapshot_pdf(
    groups: list[dict[str, Any]], settings: dict[str, str], stockist_label: str = "All Stockists"
) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=landscape(A4), leftMargin=10 * mm, rightMargin=10 * mm,
        topMargin=12 * mm, bottomMargin=12 * mm, title="Inventory Snapshot",
    )
    styles = getSampleStyleSheet()
    elements: list[Any] = [
        Paragraph(
            f"<b>{html.escape(settings.get('business_name') or 'Medical Stock & Supply')} — Inventory Snapshot</b>",
            ParagraphStyle("SnapTitle", parent=styles["Heading1"], fontSize=14, textColor=colors.HexColor("#0f766e")),
        ),
        Paragraph(
            f"Scope: {html.escape(stockist_label)} &nbsp;|&nbsp; Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')} "
            f"&nbsp;|&nbsp; Products: {len(groups)}",
            ParagraphStyle("SnapSub", parent=styles["Normal"], fontSize=8.5, textColor=colors.HexColor("#475569"), spaceAfter=8),
        ),
    ]
    headers = ["Product / Variant", "Stockist", "Batch", "Expiry", "Status", "Buy Rate", "MRP", "Avail Qty", "Origin (Company / Bill / Date)"]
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
        style_cmds.extend([
            ("SPAN", (0, row_idx), (6, row_idx)),
            ("BACKGROUND", (0, row_idx), (-1, row_idx), colors.HexColor("#e2e8f0")),
            ("FONTNAME", (0, row_idx), (-1, row_idx), "Helvetica-Bold"),
        ])
        row_idx += 1
        for lot in grp["lots"]:
            origin = " / ".join(
                x for x in [lot["company_name"] or "-", lot["source_bill_no"] or f"Doc#{lot['source_doc_id']}", lot["source_bill_date"] or ""] if x
            )
            rows.append([
                "   • Lot #" + str(lot["lot_id"]),
                lot["stockist_name"],
                lot["batch_no"] or "-",
                lot["expiry_norm"] or lot["expiry_raw"] or "-",
                lot["expiry_status"],
                f"{lot['purchase_rate']:,.2f}",
                f"{lot['mrp']:,.2f}",
                _qty(lot["available_qty"]),
                origin,
            ])
            row_idx += 1

    tbl = Table(rows, colWidths=[58 * mm, 32 * mm, 24 * mm, 19 * mm, 21 * mm, 20 * mm, 20 * mm, 18 * mm, 64 * mm], repeatRows=1)
    tbl.setStyle(TableStyle(style_cmds))
    elements.append(tbl)
    doc.build(elements)
    return buf.getvalue()


def generate_inventory_snapshot_html(
    groups: list[dict[str, Any]], settings: dict[str, str], stockist_label: str = "All Stockists"
) -> str:
    sellable_units = sum(float(g.get("sellable_qty", g["total_available_qty"])) for g in groups)
    sellable_value = sum(float(g.get("sellable_stock_value", g["total_stock_value"])) for g in groups)
    expired_value = sum(float(g.get("expired_stock_value", 0.0)) for g in groups)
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
                    <td>{html.escape(l['stockist_name'])}</td>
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
                    <thead><tr><th>Stockist</th><th>Batch</th><th>Expiry</th><th>Status</th><th class="num">Buy Rate</th><th class="num">MRP</th><th class="num">Qty</th><th>Origin (Company | Bill | Date)</th></tr></thead>
                    <tbody>{''.join(lot_rows)}</tbody>
                </table></div>
            </section>"""
        )

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Inventory Snapshot — {html.escape(settings.get('business_name') or 'Inventory')}</title>
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f3f6fa;color:#0f172a;margin:0;padding:16px}}
.wrap{{max-width:1050px;margin:0 auto}}
header{{background:#0f766e;color:#fff;padding:16px 20px;border-radius:12px;margin-bottom:14px}}
header h1{{margin:0 0 4px;font-size:20px}}
.meta{{font-size:13px;opacity:.92}}
.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:14px}}
.stat{{background:#fff;padding:12px;border-radius:10px;border:1px solid #dfe6ef}}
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
<div class="meta">Scope: {html.escape(stockist_label)} &bull; Read-only snapshot generated {datetime.now().strftime('%Y-%m-%d %H:%M')}</div></header>
<div class="stats">
  <div class="stat"><small>Products</small><strong>{len(groups)}</strong></div>
  <div class="stat"><small>Sellable Units</small><strong>{_qty(sellable_units)}</strong></div>
  <div class="stat"><small>Sellable Value</small><strong>Rs. {sellable_value:,.2f}</strong></div>
  <div class="stat"><small>Expired Value</small><strong>Rs. {expired_value:,.2f}</strong></div>
</div>
{''.join(blocks) or '<p>No stock available.</p>'}
</div></body></html>"""


def generate_inventory_csv(groups: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Product", "Manufacturer", "Lot ID", "Stockist", "Batch", "Expiry",
        "Expiry Status", "Purchase Rate", "MRP", "PTR / Sale Rate", "Available Qty",
        "Initial Qty", "Free Qty", "Origin Company", "Source Bill No", "Source Bill Date", "Entry Mode",
    ])
    for grp in groups:
        for l in grp["lots"]:
            writer.writerow([
                grp["canonical_name"], grp["manufacturer"], l["lot_id"], l["stockist_name"],
                l["batch_no"], l["expiry_norm"] or l["expiry_raw"], l["expiry_status"],
                l["purchase_rate"], l["mrp"], l["sale_rate"], l["available_qty"],
                l["initial_qty"], l["free_qty"], l["company_name"],
                l["source_bill_no"], l["source_bill_date"], l["source_entry_mode"],
            ])
    return buf.getvalue()


def generate_sale_register_csv(bills: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Bill Number", "Rev", "Title", "Date", "Stockist", "Party", "Clinic/Business",
        "Items", "Subtotal", "Bonus", "Discount", "Tax", "Net Total", "Paid", "Balance Due", "Installments", "Status",
    ])
    for b in bills:
        writer.writerow([
            b["bill_number"], f"Rev#{b.get('revision_no', 1)}", b["bill_title"], b["bill_date"],
            b["stockist_name"], b["party_name"], b.get("party_clinic", ""), b.get("item_count", 0),
            b["subtotal"], b.get("bonus_total", 0), b["discount_total"], b["tax_total"], b["net_total"],
            b["amount_paid"], b["balance_due"], b.get("payment_count", 0), b["payment_status"],
        ])
    return buf.getvalue()
