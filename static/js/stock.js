/** Stock: products with their batches, and lists of them to print or to send. */
import { api, download, withQuery } from "./api.js";
import { $, fill, html } from "./dom.js";
import { fillSelect } from "./fields.js";
import { money, plural, quantity } from "./format.js";
import { openEditLot, openTrace, openWriteOff } from "./lot.js";
import { shareFile } from "./share.js";
import { latestOnly, onActions, onClick, showError, whenIdle } from "./ui.js";
import { emptyState, figure, stockGroup } from "./views.js";
import { onLists, workspace } from "./workspace.js";

const PRODUCTS_PER_PAGE = 40; // thousands at once would freeze a phone

let groups = [];
let productsShown = PRODUCTS_PER_PAGE;
const folded = new Set(); // products whose batches the user has closed
const latest = latestOnly();

const filters = () => ({
  stockist_id: $("stockStockist").value, search: $("stockSearch").value.trim(), include_zero: $("stockZero").checked ? "true" : "",
});

export async function show() {
  await latest(() => api(withQuery("/api/inventory", filters())), (result) => {
    groups = result;
    render();
  });
}

function filterChanged() {
  productsShown = PRODUCTS_PER_PAGE;
  return show();
}

const lots = () => groups.flatMap((group) => group.lots.map((lot) => ({ ...lot, product_name: group.canonical_name })));
const lotById = (id) => lots().find((lot) => lot.lot_id === Number(id));

const lotActions = (lot) => html`
  <button type="button" class="btn btn-sm btn-soft" data-do="trace" data-id="${lot.lot_id}">History</button>
  <button type="button" class="btn btn-sm" data-do="edit" data-id="${lot.lot_id}">Edit</button>
  ${lot.available_qty > 0 && html`<button type="button" class="btn btn-sm ${lot.expiry_status === "EXPIRED" && "btn-danger"}" data-do="writeOff" data-id="${lot.lot_id}">Write off</button>`}`;

function render() {
  const sum = (key) => groups.reduce((total, group) => total + group[key], 0);
  const expiredValue = sum("expired_stock_value");
  fill($("stockFigures"), html`
    ${figure("Products", quantity(groups.length))}
    ${figure("Can be sold", quantity(sum("sellable_qty")), { note: "units" })}
    ${figure("Worth", money(sum("sellable_stock_value")), { note: "at buying rates" })}
    ${figure("Expired", money(expiredValue), { tone: expiredValue > 0 && "red", note: "to be written off" })}`);

  const oversold = lots().filter((lot) => lot.available_qty < 0);
  fill($("stockAlerts"), oversold.length > 0 && html`
    <div class="banner banner-err">
      More was sold than there was, which happens when two people sell the last units at the same moment. Correct the bill, or the quantity:
      <ul>${oversold.slice(0, 5).map((lot) => html`<li>${lot.product_name}, batch ${lot.batch_no || "-"}: ${quantity(lot.available_qty)}</li>`)}</ul>
      ${oversold.length > 5 && `and ${plural(oversold.length - 5, "more batch", "more batches")}`}
    </div>`);

  const filtered = Object.values(filters()).some(Boolean);
  fill($("stockList"), groups.length === 0
    ? emptyState("Nothing found", filtered ? "Try other words, or all stockists." : "Add stock under Intake.")
    : html`
      ${groups.slice(0, productsShown).map((group) => stockGroup(group, lotActions, { open: !folded.has(group.product_id) }))}
      ${groups.length > productsShown && html`<div class="show-more">
        <button type="button" class="btn" data-do="more">Show more (${quantity(groups.length - productsShown)} left)</button></div>`}`);
}

// ---------- Set-up ----------

onLists(() => fillSelect($("stockStockist"), workspace.stockists.map((row) => [row.stockist_id, row.name]), "All stockists"));

$("stockSearch").addEventListener("input", whenIdle(filterChanged));
for (const id of ["stockStockist", "stockZero"]) $(id).addEventListener("change", () => filterChanged().catch(showError));

$("stockList").addEventListener("toggle", (event) => {
  const id = Number(event.target.dataset.product);
  if (event.target.open) folded.delete(id);
  else folded.add(id);
}, true);
onActions($("stockList"), {
  trace: ({ id }) => openTrace(id),
  edit: ({ id }) => openEditLot(lotById(id)),
  writeOff: ({ id }) => openWriteOff(lotById(id)),
  more: () => {
    productsShown += PRODUCTS_PER_PAGE;
    render();
  },
});

const snapshot = (fmt) => withQuery("/api/snapshot", { fmt, stockist_id: $("stockStockist").value });

for (const [id, format] of [["btnStockHtml", "html"], ["btnStockPdf", "pdf"], ["btnStockCsv", "csv"]]) {
  onClick(id, () => download(snapshot(format), "Preparing the stock list…"));
}
onClick("btnStockShare", () => shareFile({ path: snapshot("pdf"), title: "Stock list", text: `Stock list of ${workspace.settings.business_name}` }));
