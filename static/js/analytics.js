/** Analytics: sales per month, goods that need attention, and who owes money. */
import { api, withQuery } from "./api.js";
import { monthChart } from "./chart.js";
import { $, fill, html } from "./dom.js";
import { FormError, fillSelect, readNumber } from "./fields.js";
import { day, expiry, moment, money, month, plural, quantity } from "./format.js";
import { openTrace, openWriteOff, reasonText } from "./lot.js";
import { whatsappLink } from "./share.js";
import { latestOnly, onActions, showError, whenIdle } from "./ui.js";
import { badge, figure, fillList, table } from "./views.js";
import { onLists, workspace } from "./workspace.js";

const latest = latestOnly();
const drawMonths = monthChart($("monthChart"));
const nothing = (text) => html`<p class="muted">${text}</p>`;

let expiring = [];

export async function show() {
  const expiringDays = readNumber($("analyticsExpiring"), "The number of days", 90);
  if (expiringDays < 1 || expiringDays > 3650) throw new FormError("Enter between 1 and 3650 days.", $("analyticsExpiring"));
  await latest(() => api(withQuery("/api/analytics", {
    stockist_id: $("analyticsStockist").value,
    low_stock: Math.min(readNumber($("analyticsLowStock"), "The low stock limit", 10), 1_000_000),
    expiring_days: Math.round(expiringDays),
    months: $("analyticsMonths").value,
  })), render);
}

function render(data) {
  const { summary } = data;
  fill($("analyticsFigures"), html`
    ${figure("All sales", money(summary.cumulative_sale), { note: plural(summary.total_bills, "bill") })}
    ${figure("Due", money(summary.cumulative_due), {
      tone: summary.cumulative_due > 0 ? "red" : "green",
      note: summary.refund_due > 0 ? `To refund: ${money(summary.refund_due)}` : `${plural(summary.pending_bills_count, "bill")} pending`,
    })}
    ${figure("This month", money(summary.current_month_sale), { note: `Due: ${money(summary.current_month_due)}` })}
    ${figure("Stock at risk", money(summary.expiry_risk_value), { tone: summary.expiry_risk_value > 0 && "amber", note: "expired or expiring" })}`);

  drawMonths(data.monthly);
  fillList("monthTable", [...data.monthly].reverse(), (rows) => table([
    ["Month", (row) => month(row.month)],
    ["Bills", (row) => quantity(row.bills_count), "num"],
    ["Pending", (row) => quantity(row.pending_bills_count), "num"],
    ["Billed", (row) => html`<strong>${money(row.sale)}</strong>`, "num"],
    ["Paid", (row) => money(row.paid), "num"],
    ["Due", (row) => html`<span class="${row.due > 0 && "tone-red"}">${money(row.due)}</span>`, "num"],
    ["Billed so far", (row) => money(row.cumulative_sale), "num"],
    ["Due so far", (row) => money(row.cumulative_due), "num"],
  ], rows), { empty: nothing("No sales yet.") });

  $("dueCount").textContent = quantity(data.top_due_parties.length);
  fillList("dueList", data.top_due_parties, (rows) => table([
    ["Party", (party) => html`<strong>${party.party_name}</strong>`],
    ["Due", (party) => html`<strong class="tone-red">${money(party.due)}</strong>`, "num"],
    ["Bills", (party) => quantity(party.pending_bills), "num"],
    ["Oldest", (party) => `${day(party.oldest_bill_date)} (${plural(party.oldest_days, "day")})`],
    ["", (party) => html`<span class="toolbar-group">
      <button type="button" class="btn btn-sm" data-tab="register" data-period="all" data-status="DUE" data-party_id="${party.party_id}">Bills</button>
      <a class="btn btn-sm btn-whatsapp" href="${whatsappLink(party.party_phone, reminder(party))}" target="_blank" rel="noopener">Remind</a></span>`],
  ], rows), { empty: nothing("Nobody owes you anything.") });

  $("lowStockCount").textContent = quantity(data.low_stock.length);
  fillList("lowStockList", data.low_stock, (rows) => table([
    ["Product", (item) => html`<strong>${item.product_name}</strong>`],
    ["", (item) => (item.status === "OUT" ? badge("EXPIRED", "Out") : badge("NEAR_EXPIRY", "Low"))],
    ["Can be sold", (item) => html`<strong>${quantity(item.available_qty)}</strong>`, "num"],
    ["Expired", (item) => html`<span class="${item.expired_qty > 0 && "tone-red"}">${quantity(item.expired_qty)}</span>`, "num"],
    ["Sold in 90 days", (item) => quantity(item.sold_90d), "num"],
    ["Lasts", (item) => (item.days_left === null ? "-" : `about ${plural(item.days_left, "day")}`), "num"],
  ], rows), { empty: nothing("There is more than this of every product.") });

  expiring = data.expiring;
  $("expiryCount").textContent = quantity(expiring.length);
  fill($("expiryFigures"), html`
    ${figure("Expired", quantity(summary.expired_count), { tone: summary.expired_count > 0 && "red" })}
    ${figure("Within 30 days", quantity(summary.expiring_30_count), { tone: summary.expiring_30_count > 0 && "amber" })}
    ${figure("Later", quantity(summary.expiring_soon_count))}
    ${figure("Worth", money(summary.expiry_risk_value), { note: "at buying rates" })}`);
  fillList("expiryList", expiring, (rows) => table([
    ["Product", (lot) => html`<strong>${lot.product_name}</strong><div class="small muted">${lot.stockist_name}</div>`],
    ["Batch", (lot) => html`<span class="mono">${lot.batch_no || "-"}</span>`],
    ["Expiry", (lot) => html`${expiry(lot.expiry_norm)} ${lot.days_left < 0 ? badge("EXPIRED") : badge("NEAR_EXPIRY", plural(lot.days_left, "day"))}`],
    ["In stock", (lot) => quantity(lot.available_qty), "num"],
    ["Worth", (lot) => money(lot.value_at_risk), "num"],
    ["", (lot) => html`<span class="toolbar-group">
      <button type="button" class="btn btn-sm btn-soft" data-do="trace" data-id="${lot.lot_id}">History</button>
      <button type="button" class="btn btn-sm btn-danger" data-do="writeOff" data-id="${lot.lot_id}">Write off</button></span>`],
  ], rows), { empty: nothing("No batch in stock expires within this time.") });

  $("writeOffCount").textContent = quantity(summary.write_off_count);
  const [mainReason] = data.write_off_by_reason;
  fill($("writeOffFigures"), html`
    ${figure("Units", quantity(summary.write_off_qty))}
    ${figure("Loss", money(summary.write_off_value), { tone: summary.write_off_value > 0 && "red" })}
    ${figure("Main reason", mainReason ? reasonText(mainReason.reason_code) : "-", { compact: true, note: mainReason && money(mainReason.loss_value) })}`);
  fillList("writeOffList", data.write_offs, (rows) => table([
    ["Product", (entry) => html`<strong>${entry.product_name}</strong>`],
    ["Batch", (entry) => html`<span class="mono">${entry.batch_no || "-"}</span>`],
    ["When", (entry) => moment(entry.created_at)],
    ["Why", (entry) => html`${reasonText(entry.reason_code)}<div class="small muted">${entry.reason.replace(/^\[\w+\] /, "")}</div>`],
    ["Units", (entry) => quantity(entry.qty), "num"],
    ["Loss", (entry) => html`<span class="tone-red">${money(entry.loss_value)}</span>`, "num"],
  ], rows), { empty: nothing("Nothing has been written off.") });
}

const reminder = (party) => (
  `Dear ${party.party_name}, this is a reminder that ${money(party.due)} is due on ${plural(party.pending_bills, "bill")}, `
  + `the oldest dated ${day(party.oldest_bill_date)}. Thank you. ${workspace.settings.business_name}`
);

// ---------- Set-up ----------

onLists(() => fillSelect($("analyticsStockist"), workspace.stockists.map((row) => [row.stockist_id, row.name]), "All stockists"));
for (const id of ["analyticsStockist", "analyticsMonths"]) $(id).addEventListener("change", () => show().catch(showError));
for (const id of ["analyticsLowStock", "analyticsExpiring"]) $(id).addEventListener("input", whenIdle(show, 500));
onActions($("expiryList"), {
  trace: ({ id }) => openTrace(id),
  writeOff: ({ id }) => openWriteOff(expiring.find((lot) => lot.lot_id === Number(id))),
});
