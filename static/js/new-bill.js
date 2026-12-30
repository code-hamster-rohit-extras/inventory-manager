/** New Bill: goods of one stockist, billed to a party. */
import { api, saveOrAsk, withQuery } from "./api.js";
import { BillLines, lotsOf, showTotals, totalsBox } from "./bill-lines.js";
import { openBill } from "./bill.js";
import { $, fill } from "./dom.js";
import { Draft } from "./drafts.js";
import { FormError, NameField, fillSelect, readNumber } from "./fields.js";
import { today } from "./format.js";
import { toRupees } from "./money.js";
import { ask, latestOnly, onClick, showError, toast } from "./ui.js";
import { dataChanged, findByName, namesOf, onLists, workspace } from "./workspace.js";

const TEXTS = {
  party_clinic: "billClinic", party_phone: "billPhone", bill_date: "billDate", tax_mode: "billTaxMode", notes: "billNotes",
  amount_paid: "billPaid", payment_method: "billPayMethod", payment_reference: "billPayReference",
};

const party = new NameField($("billParty"), {
  names: () => namesOf(workspace.parties), choose: "Select party…", add: "+ New party…",
  onChange: (name) => {
    const known = findByName(workspace.parties, name);
    if (!known) return;
    $("billClinic").value = known.clinic_name;
    $("billPhone").value = known.phone;
  },
});
fill($("billTotals"), totalsBox);
const lines = new BillLines($("billLines"), () => showTotals($("billTotals"), lines.totals()));
const latest = latestOnly();
let stockistId = ""; // whose goods are in the lines
let draftItems = null; // lines from a draft, which wait for the list of batches

function snapshot() {
  if (!party.value && !$("billNotes").value && lines.isEmpty && !draftItems) return null;
  return {
    stockist_id: stockistId, party_name: party.value, has_paid: $("billHasPaid").checked, items: draftItems ?? lines.snapshot(),
    ...Object.fromEntries(Object.entries(TEXTS).map(([name, id]) => [name, $(id).value])),
  };
}

const draft = new Draft("bill", $("billCard"), snapshot);

function openForm(bill = {}) {
  const values = { bill_date: today(), tax_mode: "INTRA", payment_method: "Cash", ...bill };
  for (const [name, id] of Object.entries(TEXTS)) $(id).value = values[name] ?? "";
  party.value = values.party_name;
  $("billHasPaid").checked = Boolean(values.has_paid);
  showPaid();
  lines.clear();
}

function showPaid() {
  $("billPaidFields").hidden = !$("billHasPaid").checked;
}

/** Loads what the stockist has. The lines of an unfinished bill stay. */
async function loadLots() {
  $("btnBillAdd").disabled = !stockistId;
  if (!stockistId) {
    lines.setLots([]);
    return;
  }
  await latest(() => api(withQuery("/api/inventory", { stockist_id: stockistId, exclude_expired: "true" })), (groups) => {
    const lots = lotsOf(groups);
    lines.setLots(lots);
    draftItems?.forEach((item) => lines.add(item));
    draftItems = null;
    $("billEmpty").hidden = lots.length > 0;
    if (lots.length && !lines.lines.length) lines.add();
  });
}

async function stockistChanged() {
  const select = $("billStockist");
  if (!lines.isEmpty && !(await ask({
    title: "Change the stockist?", text: "The items on this bill belong to the other stockist and will be removed.", confirm: "Change", danger: true,
  }))) {
    select.value = stockistId;
    return;
  }
  stockistId = select.value;
  draftItems = null;
  lines.clear();
  draft.saveSoon();
  await loadLots();
}

async function create() {
  if (!stockistId) throw new FormError("Select the stockist.", $("billStockist"));
  if (!party.value) throw new FormError("Select or enter the party.", party.field);
  if (!$("billDate").value) throw new FormError("Enter the date of the bill.", $("billDate"));
  const items = lines.read();
  const hasPaid = $("billHasPaid").checked;
  const paid = hasPaid ? readNumber($("billPaid"), "The amount paid") : 0;
  if (hasPaid && !paid) throw new FormError("Enter how much the party has paid, or untick “Party has paid”.", $("billPaid"));
  const text = (id) => $(id).value.trim();
  let bill;
  try {
    bill = await saveOrAsk("/api/sales", {
      stockist_id: Number(stockistId), party_name: party.value, party_clinic: text("billClinic"), party_phone: text("billPhone"),
      bill_date: text("billDate"), tax_mode: text("billTaxMode"), notes: text("billNotes"),
      amount_paid: paid, payment_method: text("billPayMethod"), payment_reference: hasPaid ? text("billPayReference") : "",
      items,
    }, { code: "excess_payment", flag: "allow_excess", title: "More than the total?", confirm: "The party really paid this", label: "Saving the bill…" });
  } catch (error) {
    if (error.code === "insufficient_stock") loadLots().catch(showError); // somebody else has just sold it
    throw error;
  }
  if (!bill) return;
  draft.clear();
  openForm();
  toast([`${bill.bill_number} is saved.`, ...bill.warnings].join(" "), bill.warnings.length > 0);
  openBill(bill);
  dataChanged();
}

export const show = loadLots;

/** Called once, when the user and the lists are known. */
export function start() {
  const kept = draft.load();
  openForm(kept ?? {});
  $("billStockist").value = kept?.stockist_id ?? "";
  stockistId = $("billStockist").value;
  if (stockistId) draftItems = kept.items;
}

onLists(() => {
  fillSelect($("billStockist"), workspace.stockists.map((row) => [row.stockist_id, row.name]), "Select stockist…");
  party.refresh();
});
$("billStockist").addEventListener("change", () => stockistChanged().catch(showError));
$("billHasPaid").addEventListener("change", () => {
  showPaid();
  if ($("billHasPaid").checked) $("billPaid").focus();
});
onClick("btnBillFull", () => {
  $("billPaid").value = toRupees(lines.totals().total) || "";
  draft.saveSoon();
});
onClick("btnBillAdd", () => lines.add().select.focus());
onClick("btnBillReset", async () => {
  if (snapshot() && !(await ask({ title: "Discard this bill?", text: "It is not saved yet.", confirm: "Discard", danger: true }))) return;
  draft.clear();
  draftItems = null;
  openForm();
  $("billStockist").value = stockistId = "";
  await loadLots();
});
onClick("btnBillCreate", create);
