/** Register: all bills, with filters, totals, and a list for the accountant. */
import { api, download, withQuery } from "./api.js";
import { openBill } from "./bill.js";
import { $, fill, html } from "./dom.js";
import { FormError, fillSelect } from "./fields.js";
import { localDay, now, quantity } from "./format.js";
import { shareBill } from "./share.js";
import { latestOnly, onActions, onClick, showError, whenIdle } from "./ui.js";
import { billCard, billFigures, emptyState } from "./views.js";
import { onLists, workspace } from "./workspace.js";

const BILLS_PER_PAGE = 50;
const FILTERS = { status: "registerStatus", stockist_id: "registerStockist", party_id: "registerParty", search: "registerSearch" };

let bills = [];
let billsShown = BILLS_PER_PAGE;
const latest = latestOnly();

/** First and last day of the chosen period. Empty means no limit. */
function days() {
  const [year, month] = [now().getFullYear(), now().getMonth()];
  const between = (from, to) => [localDay(from), localDay(to)];
  switch ($("registerPeriod").value) {
    case "this-month": return between(new Date(year, month, 1), new Date(year, month + 1, 0));
    case "last-month": return between(new Date(year, month - 1, 1), new Date(year, month, 0));
    case "financial-year": { // April to March
      const start = month >= 3 ? year : year - 1;
      return between(new Date(start, 3, 1), new Date(start + 1, 2, 31));
    }
    case "custom": return [$("registerFrom").value, $("registerTo").value];
    default: return ["", ""];
  }
}

function filters() {
  const [from, to] = days();
  if (from && to && from > to) throw new FormError("The first day is after the last day.", $("registerFrom"));
  return { ...Object.fromEntries(Object.entries(FILTERS).map(([name, id]) => [name, $(id).value.trim()])), date_from: from, date_to: to };
}

/** @param {{ period?: string, status?: string, party_id?: string }} preset filters that a figure elsewhere stands for */
export async function show({ period = "", ...preset } = {}) {
  if (period) {
    $("registerPeriod").value = period;
    for (const [name, id] of Object.entries(FILTERS)) $(id).value = preset[name] ?? "";
    billsShown = BILLS_PER_PAGE;
  }
  $("registerCustom").hidden = $("registerPeriod").value !== "custom";
  await latest(() => api(withQuery("/api/sales", { ...filters(), limit: billsShown })), (result) => {
    bills = result.bills;
    fill($("registerFigures"), billFigures(result.summary));
    fill($("registerList"), bills.length === 0
      ? emptyState("No bills found", "Choose another period, or create a bill under New Bill.")
      : html`
        ${bills.map((bill) => billCard(bill, html`
          <button type="button" class="btn btn-sm" data-do="open" data-id="${bill.bill_id}">View</button>
          <button type="button" class="btn btn-sm btn-whatsapp" data-do="share" data-id="${bill.bill_id}">WhatsApp</button>`))}
        ${result.summary.count > bills.length && html`<div class="show-more">
          <button type="button" class="btn" data-do="more">Show more (${quantity(result.summary.count - bills.length)} left)</button></div>`}`);
  });
}

function filterChanged() {
  billsShown = BILLS_PER_PAGE;
  return show();
}

// ---------- Set-up ----------

onLists(() => {
  fillSelect($("registerStockist"), workspace.stockists.map((row) => [row.stockist_id, row.name]), "All stockists");
  fillSelect($("registerParty"), workspace.parties.map((row) => [row.party_id, row.name]), "All parties");
});
for (const id of ["registerPeriod", "registerFrom", "registerTo", "registerStatus", "registerStockist", "registerParty"]) {
  $(id).addEventListener("change", () => filterChanged().catch(showError));
}
$("registerSearch").addEventListener("input", whenIdle(filterChanged));
onClick("btnRegisterCsv", () => download(withQuery("/api/sales/export/csv", filters()), "Preparing the register…"));
onActions($("registerList"), {
  open: ({ id }) => openBill(Number(id)),
  share: ({ id }) => shareBill(bills.find((bill) => bill.bill_id === Number(id))),
  more: () => {
    billsShown += BILLS_PER_PAGE;
    return show();
  },
});
