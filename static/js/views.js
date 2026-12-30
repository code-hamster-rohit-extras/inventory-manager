/** Stock and bills as the app and the page for viewers show them. */
import { $, fill, html } from "./dom.js";
import { day, expiry, moment, money, plural, quantity } from "./format.js";
import { attachments } from "./photos.js";

const STATUS = {
  OK: "OK", NEAR_EXPIRY: "Near expiry", EXPIRED: "Expired", UNKNOWN: "No expiry", OVERSOLD: "Oversold",
  PAID: "Paid", PARTIAL: "Part paid", UNPAID: "Unpaid", VOID: "Void",
};
const MOVEMENTS = {
  IN: "Received", OUT: "Sold", ADJUST: "Adjusted", EDIT: "Corrected", WRITE_OFF: "Written off", SALE_RETURN: "Returned",
  VOID_RETURN: "Bill voided", EDIT_OUT: "Bill changed", EDIT_RETURN: "Bill changed",
};

// ---------- Building blocks ----------

export const icon = (name, look = "") => html`<svg class="icon ${look}" aria-hidden="true"><use href="#i-${name}"></use></svg>`;

export const badge = (status, text = STATUS[status] ?? status) => html`<span class="badge badge-${status.toLowerCase()}">${text}</span>`;

export const fact = (label, value) => html`<div class="fact"><small>${label}</small><span>${value}</span></div>`;

export const figure = (label, value, { note = "", tone = "", compact = false } = {}) => html`
  <div class="stat-card ${compact && "compact"}">
    <small>${label}</small><strong class="${tone && `tone-${tone}`}">${value}</strong>${note && html`<span class="stat-sub">${note}</span>`}
  </div>`;

export const joined = (...parts) => parts.filter(Boolean).join(" • ");

export const extraFields = (fields) => {
  const entries = Object.entries(fields || {});
  return entries.length > 0 && html`<div class="kv-list">${entries.map(([name, value]) => html`<span class="kv-chip"><b>${name}:</b> ${value}</span>`)}</div>`;
};

export const emptyState = (title, text = "") => html`<div class="empty-state"><h4>${title}</h4>${text && html`<p>${text}</p>`}</div>`;

export const section = (title, content, aside = "") => html`<div class="sec-block"><h3><span>${title}</span>${aside}</h3>${content}</div>`;

/** Columns: [title, (row) => content, "num" for figures]. On phones every cell shows the title of its column. */
export const table = (columns, rows, rowClass = () => "") => html`
  <table class="m-tbl">
    <thead><tr>${columns.map(([title, , kind]) => html`<th class="${kind}">${title}</th>`)}</tr></thead>
    <tbody>${rows.map((row) => html`<tr class="${rowClass(row)}">${
      columns.map(([title, cell, kind]) => html`<td class="${kind}" data-label="${title}"><div>${cell(row)}</div></td>`)
    }</tr>`)}</tbody>
  </table>`;

const openedLists = new Set();

/** Fills an element with the first rows of a list, and a button for all of them. `content(rows)` draws the rows. */
export function fillList(id, rows, content, { empty, first = 15 }) {
  const shown = openedLists.has(id) ? rows : rows.slice(0, first);
  fill($(id), rows.length === 0 ? empty : html`
    ${content(shown)}
    ${shown.length < rows.length && html`<div class="show-more"><button type="button" class="btn btn-sm">Show all ${quantity(rows.length)}</button></div>`}`);
  $(id).querySelector(":scope > .show-more button")?.addEventListener("click", () => {
    openedLists.add(id);
    fillList(id, rows, content, { empty, first });
  });
}

/** Changes to a bill or a batch, newest first. */
export const changeLog = (entries) => (entries.length === 0 ? html`<div class="muted">No changes yet.</div>` : [...entries].reverse().map((entry) => html`
  <div class="log-item">
    <strong>${joined(entry.revision_no && `Version ${entry.revision_no}`, moment(entry.modified_at || entry.edited_at))}</strong>
    • ${entry.modified_by || entry.edited_by || "Owner"}
    ${entry.reason && html`<div class="muted">${entry.reason}</div>`}
    <ul>${(entry.changes || []).map((change) => html`<li>${change}</li>`)}</ul>
  </div>`));

// ---------- Stock ----------

/** A product with its batches. `lotActions(lot)` returns the buttons; without `cost`, what was paid is left out. */
export function stockGroup(group, lotActions, { cost = true, open = true } = {}) {
  const inStock = group.lots.filter((lot) => lot.available_qty > 0).map((lot) => lot.expiry_status);
  const worst = ["EXPIRED", "NEAR_EXPIRY"].find((status) => inStock.includes(status));
  return html`
    <details class="product-group" data-product="${group.product_id}" ${open && "open"}>
      <summary>
        <div class="product-name">
          ${icon("down", "chev")}
          <div>
            <h3>${group.canonical_name}</h3>
            <span class="muted">${joined(group.manufacturer, group.pack_size, group.hsn_code && `HSN ${group.hsn_code}`)}</span>
          </div>
        </div>
        <div class="toolbar-group">
          ${group.lots.some((lot) => lot.available_qty < 0) && badge("OVERSOLD")}
          ${worst && badge(worst)}
          <span class="badge">${plural(group.variant_count, "batch", "batches")}</span>
          <span class="badge badge-teal">Qty: ${quantity(group.total_available_qty)}</span>
        </div>
      </summary>
      ${group.lots.map((lot) => html`
        <div class="lot-card">
          <div class="facts">
            ${fact("Stockist", lot.stockist_name)}
            ${fact("Batch", html`<strong class="mono">${lot.batch_no || "-"}</strong>`)}
            ${fact("Expiry", html`${expiry(lot.expiry_norm, lot.expiry_raw)} ${badge(lot.expiry_status)}`)}
            ${fact("In stock", html`<strong>${quantity(lot.available_qty)}</strong> ${lot.available_qty < 0 && badge("OVERSOLD")} ${lot.is_disposed && badge("VOID", "Written off")}`)}
            ${cost && fact("Buy rate", money(lot.purchase_rate))}
            ${fact("MRP", money(lot.mrp))}
            ${fact("PTR", money(lot.sale_rate))}
            ${lot.rack_location && fact("Rack", lot.rack_location)}
            ${fact("From", html`<span class="muted">${lot.company_name || "-"} / ${lot.source_bill_no || `intake of ${day(lot.source_bill_date)}`}</span>`)}
          </div>
          <div class="record-actions">${lotActions(lot)}</div>
        </div>`)}
    </details>`;
}

/** Where a batch came from. */
export const originView = (doc, photoAddress) => html`
  <div class="facts three">
    ${fact("Company", html`<strong>${doc.company_name || "-"}</strong>`)}
    ${fact("Stockist", html`<strong>${doc.stockist_name}</strong>`)}
    ${fact("Bill / date", `${doc.bill_no || "No bill no."} (${day(doc.bill_date)})`)}
  </div>
  ${attachments(doc.images, photoAddress) || html`<p class="muted">No photos.</p>`}`;

/** The whole life of a batch. */
export function traceView({ lot, origin_document: doc, forward_sales: sales, movements }, photoAddress) {
  return html`
    <div class="banner banner-info">
      Batch <strong class="mono">${lot.batch_no || "-"}</strong> • Expiry ${expiry(lot.expiry_norm, lot.expiry_raw)} • Buy rate ${money(lot.purchase_rate)}
      • MRP ${money(lot.mrp)} • ${quantity(lot.available_qty)} left of ${quantity(lot.initial_qty + lot.free_qty)}
    </div>
    ${originView(doc, photoAddress)}
    ${extraFields({ ...doc.extra_fields, ...lot.extra_fields })}
    ${section("Sold", sales.length === 0 ? html`<div class="muted">Not sold yet.</div>` : table([
      ["Bill", (sale) => html`<span class="mono">${sale.bill_number}</span>`],
      ["Date", (sale) => day(sale.bill_date)],
      ["Party", (sale) => sale.party_name],
      ["Qty", (sale) => quantity(sale.qty), "num"],
      ["Bonus", (sale) => `${quantity(sale.bonus_pct)}%`, "num"],
      ["PTR", (sale) => money(sale.ptr), "num"],
      ["Status", (sale) => badge(sale.payment_status)],
    ], sales))}
    ${section("Movements", table([
      ["Time", (move) => moment(move.created_at)],
      ["What", (move) => MOVEMENTS[move.movement_type] ?? move.movement_type],
      ["Qty", (move) => html`<strong>${move.qty_delta > 0 && "+"}${quantity(move.qty_delta)}</strong>`, "num"],
      ["Reason", (move) => joined(move.reason, move.party_name)],
    ], movements))}
    ${section("Changes", changeLog(lot.modification_log))}`;
}

// ---------- Bills ----------

export const billFigures = (summary) => html`
  ${figure("Bills", quantity(summary.count), { note: summary.void_count > 0 && `${quantity(summary.void_count)} of them void` })}
  ${figure("Billed", money(summary.total_billed), { note: "after returns" })}
  ${figure("Paid", money(summary.total_paid), { tone: "green" })}
  ${figure("Due", money(summary.total_due), { tone: summary.total_due > 0 && "red", note: summary.total_refund_due > 0 && `To refund: ${money(summary.total_refund_due)}` })}`;

export const billCard = (bill, actions) => html`
  <div class="record-card">
    <div class="record-top">
      <div>
        <div class="record-title">${joined(bill.party_name, bill.party_clinic)} ${bill.revision_no > 1 && html`<span class="badge badge-teal">Version ${bill.revision_no}</span>`}</div>
        <div class="muted mono">${bill.bill_number} • ${day(bill.bill_date)}</div>
      </div>
      ${badge(bill.payment_status)}
    </div>
    <div class="facts many">
      ${fact("Stockist", bill.stockist_name)}
      ${fact("Items", quantity(bill.item_count))}
      ${fact("Total", html`<strong>${money(bill.effective_net)}</strong>`)}
      ${bill.credit_total > 0 && fact("Returned", money(bill.credit_total))}
      ${fact("Paid", money(bill.amount_paid))}
      ${fact("Due", html`<strong class="${bill.balance_due > 0 && "tone-red"}">${money(bill.balance_due)}</strong>`)}
      ${bill.refund_due > 0 && fact("To refund", html`<strong class="tone-amber">${money(bill.refund_due)}</strong>`)}
    </div>
    <div class="record-actions">${actions}</div>
  </div>`;

export const billHead = (bill) => html`
  ${Boolean(bill.is_void) && html`<div class="banner banner-err">Voided: ${bill.void_reason}</div>`}
  ${bill.renumbered_from && html`<div class="banner banner-info">This bill was ${bill.renumbered_from} at first. Another bill got that number at the same moment. If you have already printed or sent it, send it again.</div>`}
  <div class="facts">
    ${fact("Stockist", html`<strong>${bill.stockist_name}</strong>`)}
    ${fact("Party", html`<strong>${joined(bill.party_name, bill.party_clinic)}</strong>`)}
    ${fact("Date", day(bill.bill_date))}
    ${fact("Status", badge(bill.payment_status))}
    ${bill.notes && fact("Notes", bill.notes)}
  </div>`;

export function billBody(bill) {
  const interState = bill.tax_mode === "INTER";
  const row = (label, value, tone = "") => html`<div class="row"><span>${label}</span><span class="${tone && `tone-${tone}`}">${value}</span></div>`;
  return html`
    <div class="sec-block">${table([
      ["Product", (item) => html`${item.product_name_snapshot}<div class="small muted">${joined(item.hsn_snapshot && `HSN ${item.hsn_snapshot}`, item.pack_snapshot, item.source_company_name)}</div>`],
      ["Batch", (item) => html`<span class="mono">${item.batch_no_snapshot || "-"}</span>`],
      ["Expiry", (item) => expiry(item.expiry_snapshot)],
      ["Qty", (item) => html`${quantity(item.qty)}${item.returned_qty > 0 && html`<div class="small tone-red">${quantity(item.returned_qty)} returned</div>`}`, "num"],
      ["Bonus", (item) => `${quantity(item.bonus_pct)}%`, "num"],
      ["MRP", (item) => money(item.mrp_snapshot), "num"],
      ["PTR", (item) => money(item.ptr), "num"],
      ["Disc", (item) => `${quantity(item.discount_pct)}%`, "num"],
      ["Amount", (item) => money(item.line_total), "num"],
    ], bill.items)}</div>
    <div class="totals-box">
      ${row("Subtotal", money(bill.subtotal))}
      ${row("Bonus", `- ${money(bill.bonus_total)}`)}
      ${row("Discount", `- ${money(bill.discount_total)}`)}
      ${row("GST", money(bill.tax_total))}
      <div class="row grand"><span>Total</span><span>${money(bill.net_total)}</span></div>
      ${bill.credit_total > 0 && [row("Credit notes", `- ${money(bill.credit_total)}`, "red"), row("To pay", html`<strong>${money(bill.effective_net)}</strong>`)]}
      ${row("Paid", html`<strong>${money(bill.amount_paid)}</strong>`, "green")}
      ${row("Due", html`<strong>${money(bill.balance_due)}</strong>`, bill.balance_due > 0 && "red")}
      ${bill.refund_due > 0 && row("To refund", html`<strong>${money(bill.refund_due)}</strong>`, "amber")}
    </div>
    ${bill.gst_summary.length > 0 && section(`GST (${interState ? "IGST" : "CGST + SGST"})`, table([
      ["GST", (rate) => `${quantity(rate.gst_pct)}%`],
      ["Taxable", (rate) => money(rate.taxable), "num"],
      ...(interState ? [["IGST", (rate) => money(rate.igst), "num"]] : [["CGST", (rate) => money(rate.cgst), "num"], ["SGST", (rate) => money(rate.sgst), "num"]]),
      ["Tax", (rate) => money(rate.total_tax), "num"],
    ], bill.gst_summary))}
    ${bill.credit_notes.length > 0 && section("Returns", bill.credit_notes.map((note) => html`
      <div class="log-item">
        <strong class="mono">${note.cn_number}</strong> • ${day(note.date)} • <strong class="tone-red">- ${money(note.amount)}</strong>
        ${note.renumbered_from && html`<div class="muted">was ${note.renumbered_from} at first</div>`}
        <div class="muted">${note.reason}</div>
        <ul>${note.items.map((item) => html`<li>${item.product_name} × ${quantity(item.qty)} (${item.condition.toLowerCase()}): ${money(item.credit_amount)}</li>`)}</ul>
      </div>`))}`;
}
