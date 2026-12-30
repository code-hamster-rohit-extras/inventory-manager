"""The stock list to print (PDF) or to send to somebody (a single HTML page)."""
from __future__ import annotations

from string import Template
from typing import Any

from reportlab.lib.pagesizes import A4, landscape

from ..clock import stamp
from ..domain.values import money_text, qty_text, rupees
from .pdf import INK, MUTED, TEAL, build, day_text, escape, expiry_text, paragraph, style, table

_STATUS = {"OK": "OK", "NEAR_EXPIRY": "Near expiry", "EXPIRED": "Expired", "UNKNOWN": "No expiry"}

Groups = list[dict[str, Any]]


def _origin(lot: dict[str, Any], separator: str) -> str:
    parts = (lot["company_name"], f"Bill {lot['source_bill_no']}" if lot["source_bill_no"] else "")
    texts = [escape(part) for part in parts if part] + ([day_text(lot["source_bill_date"])] if lot["source_bill_date"] else [])
    return separator.join(texts) or "-"


def stock_pdf(groups: Groups, settings: dict[str, str], scope: str) -> bytes:
    rows, first_rows = [], []
    for group in groups:
        first_rows.append(("LINEABOVE", (0, len(rows) + 1), (-1, len(rows) + 1), 0.9, MUTED))
        product = f"<b>{escape(group['canonical_name'])}</b>"
        if group["manufacturer"]:
            product += f"<br/><font size='6.5' color='#64748b'>{escape(group['manufacturer'])}</font>"
        if len(group["lots"]) > 1:
            product += f"<br/><font size='6.5'>Total: {qty_text(group['total_available_qty'])}</font>"
        for lot in group["lots"]:
            rows.append([
                product, escape(lot["stockist_name"]), escape(lot["batch_no"] or "-"), expiry_text(lot["expiry_norm"], lot["expiry_raw"]),
                _STATUS[lot["expiry_status"]], money_text(lot["purchase_rate"]), money_text(lot["mrp"]), qty_text(lot["available_qty"]),
                _origin(lot, " / "),
            ])
            product = ""
    business = escape(settings.get("business_name") or "Medical Stock & Supply")
    head = ["Product", "Stockist", "Batch", "Expiry", "Status", "Buy rate", "MRP", "In stock", "From (company / bill / date)"]
    return build([
        paragraph(f"{business} - Stock list", style(14, fontName="Helvetica-Bold", textColor=TEAL, spaceAfter=3)),
        paragraph(f"{escape(scope)} | {len(groups)} products | {_values(groups)}", style(8.5, textColor=MUTED, spaceAfter=8)),
        table(head, rows, [66, 38, 26, 16, 20, 20, 20, 18, 51], numbers=(5, 6, 7), color=INK, extra=tuple(first_rows)),
    ], "Stock list", landscape(A4))


def _values(groups: Groups) -> str:
    sellable, expired = (sum(group[key] for group in groups) for key in ("sellable_stock_value", "expired_stock_value"))
    return f"Sellable stock {rupees(sellable)}" + (f", expired {rupees(expired)}" if expired else "")


_PAGE = Template("""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>$business - Stock list</title>
<style>
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f3f6fa;color:#0f172a;margin:0;padding:16px}
.wrap{max-width:1050px;margin:0 auto}
header{background:#0f766e;color:#fff;padding:16px 20px;border-radius:12px;margin-bottom:14px}
header h1{margin:0 0 4px;font-size:20px}
header p{margin:0;font-size:13px;opacity:.92}
section{background:#fff;border:1px solid #cbd5e1;border-radius:10px;margin-bottom:12px;overflow-x:auto}
h2{display:flex;justify-content:space-between;gap:8px;margin:0;padding:10px 14px;background:#f8fafc;font-size:14px}
h2 small,td small{color:#64748b;font-weight:400}
table{width:100%;border-collapse:collapse;font-size:12.5px}
th,td{padding:7px 10px;border-top:1px solid #e2e8f0;text-align:left;white-space:nowrap}
th{color:#475569;font-size:11px;text-transform:uppercase}
.num{text-align:right}
.near_expiry{color:#92400e;font-weight:600}.expired{color:#991b1b;font-weight:600}
@media print{body{background:#fff;padding:0}section{break-inside:avoid}}
</style></head>
<body><div class="wrap">
<header><h1>$business - Stock list</h1><p>$scope &bull; $count products &bull; $values &bull; $printed</p></header>
$sections
</div></body></html>
""")


def stock_html(groups: Groups, settings: dict[str, str], scope: str) -> str:
    sections = []
    for group in groups:
        lots = "".join(
            f"<tr><td>{escape(lot['stockist_name'])}</td><td>{escape(lot['batch_no'] or '-')}</td>"
            f"<td>{expiry_text(lot['expiry_norm'], lot['expiry_raw'])}</td>"
            f"<td class='{lot['expiry_status'].lower()}'>{_STATUS[lot['expiry_status']]}</td>"
            f"<td class='num'>{rupees(lot['purchase_rate'])}</td><td class='num'>{rupees(lot['mrp'])}</td>"
            f"<td class='num'><strong>{qty_text(lot['available_qty'])}</strong></td><td><small>{_origin(lot, ' &bull; ')}</small></td></tr>"
            for lot in group["lots"]
        )
        sections.append(
            f"<section><h2><span>{escape(group['canonical_name'])} <small>{escape(group['manufacturer'])}</small></span>"
            f"<span>{qty_text(group['total_available_qty'])}</span></h2><table><thead><tr><th>Stockist</th><th>Batch</th><th>Expiry</th>"
            "<th>Status</th><th class='num'>Buy rate</th><th class='num'>MRP</th><th class='num'>In stock</th><th>From</th></tr></thead>"
            f"<tbody>{lots}</tbody></table></section>"
        )
    return _PAGE.substitute(
        business=escape(settings.get("business_name") or "Medical Stock & Supply"), scope=escape(scope), count=len(groups),
        values=_values(groups), printed=stamp(), sections="\n".join(sections) or "<p>Nothing is in stock.</p>",
    )
