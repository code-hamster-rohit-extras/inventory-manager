/** One batch: its history, corrections and write-offs. */
import { api } from "./api.js";
import { html } from "./dom.js";
import { FormError, NameField, readNumber } from "./fields.js";
import { expiry, money, quantity } from "./format.js";
import { uploadAddress } from "./photos.js";
import { onActions, openDialog, toast } from "./ui.js";
import { traceView } from "./views.js";
import { dataChanged, nameKey, namesOf, productNames, workspace } from "./workspace.js";

const PRICES = { purchase_rate: "Buy rate", mrp: "MRP", sale_rate: "PTR", discount_pct: "Disc %", gst_pct: "GST %" };
const TEXTS = {
  batch_no: ["Batch", ""], expiry_date: ["Expiry", "MM/YYYY"], hsn_code: ["HSN", ""], pack_size: ["Pack", ""],
  rack_location: ["Rack / shelf", "e.g. A-2"], mfg_date: ["Mfg date", "MM/YYYY"],
};
const REASONS = [
  ["EXPIRED", "Expired"], ["DAMAGED", "Damaged"], ["RETURNED_TO_SUPPLIER", "Returned to supplier"], ["WRONG_ENTRY", "Wrong entry"],
  ["THEFT_LOSS", "Lost or missing"], ["SAMPLE", "Sample"], ["OTHER", "Other"],
];

export const reasonText = (code) => REASONS.find(([known]) => known === code)?.[1] ?? code;

export async function openTrace(id) {
  const trace = await api(`/api/lots/${id}/trace`);
  openDialog(`${trace.lot.product_name}, batch ${trace.lot.batch_no || "-"}`, traceView(trace, uploadAddress));
}

// ---------- Corrections ----------

/** Only what was really changed is sent, so that two people can correct different things at once. */
export function openEditLot(lot) {
  const texts = { ...lot, expiry_date: lot.expiry_norm ? expiry(lot.expiry_norm) : lot.expiry_raw };
  const dialog = openDialog(`Edit ${lot.product_name}`, html`
    <div class="grid grid-2">
      <label class="field span-full" data-name="product_name">Product *</label>
      <label class="field" data-name="stockist_name">Stockist *</label>
      <label class="field" data-name="company_name">Company</label>
      <label class="field">In stock<input name="available_qty" type="number" step="any" min="0" inputmode="decimal" value="${lot.available_qty}"></label>
      ${Object.entries(PRICES).map(([name, label]) => html`
        <label class="field">${label}<input name="${name}" type="number" step="any" min="0" inputmode="decimal" placeholder="0" value="${lot[name] || ""}"></label>`)}
      ${Object.entries(TEXTS).map(([name, [label, placeholder]]) => html`
        <label class="field">${label}<input name="${name}" value="${texts[name]}" placeholder="${placeholder}" maxlength="100"></label>`)}
      <label class="field span-full">Why?<input name="reason" placeholder="Optional" maxlength="300"></label>
    </div>
    <div class="form-end"><button type="button" class="btn btn-primary" data-do="save">Save</button></div>`, { form: true });

  const input = (name) => dialog.querySelector(`input[name="${name}"]`);
  const label = (name) => dialog.querySelector(`[data-name="${name}"]`);
  const company = new NameField(label("company_name"), {
    names: () => namesOf(workspace.companies), choose: "No company", add: "+ New company…", onChange: () => product.refresh(),
  });
  company.value = lot.company_name;
  const product = new NameField(label("product_name"), { names: () => productNames(company.value), choose: "Select product…", add: "+ New product…" });
  product.value = lot.product_name;
  const stockist = new NameField(label("stockist_name"), { names: () => namesOf(workspace.stockists), choose: "Select stockist…", add: "+ New stockist…" });
  stockist.value = lot.stockist_name;
  let shownQty = lot.available_qty;

  function changes() {
    const changed = {};
    for (const [name, field] of Object.entries({ product_name: product, stockist_name: stockist, company_name: company })) {
      if (!field.value && name !== "company_name") throw new FormError(`Choose the ${name.split("_")[0]}.`, field.field);
      if (nameKey(field.value) !== nameKey(lot[name])) changed[name] = field.value;
    }
    for (const [name, title] of Object.entries(PRICES)) {
      const number = readNumber(input(name), title);
      if (number !== lot[name]) changed[name] = number;
    }
    for (const name of Object.keys(TEXTS)) {
      if (input(name).value.trim() !== (texts[name] || "")) changed[name] = input(name).value.trim();
    }
    const qty = readNumber(input("available_qty"), "The quantity", null);
    if (qty === null) throw new FormError("Enter how much is in stock, or 0 if nothing is left.", input("available_qty"));
    if (qty !== shownQty) Object.assign(changed, { available_qty: qty, expected_available_qty: shownQty });
    return changed;
  }

  onActions(dialog, {
    save: async () => {
      const changed = changes();
      if (!Object.keys(changed).length) {
        dialog.close();
        return;
      }
      try {
        await api(`/api/lots/${lot.lot_id}`, { method: "PUT", body: { ...changed, reason: input("reason").value.trim() } });
      } catch (error) {
        if (error.code === "stock_changed") { // somebody sold some of it meanwhile
          shownQty = error.details.available_qty;
          input("available_qty").value = shownQty;
          error.field = input("available_qty");
        }
        throw error;
      }
      dialog.close();
      toast("Batch updated.");
      dataChanged();
    },
  });
}

// ---------- Write-offs ----------

/** Takes goods out of stock. The batch and its history stay. */
export function openWriteOff(lot) {
  const expired = lot.expiry_status === "EXPIRED" || lot.bucket === "EXPIRED";
  const dialog = openDialog("Write off stock", html`
    <div class="banner banner-warn">
      <strong>${lot.product_name}</strong>, batch <strong class="mono">${lot.batch_no || "-"}</strong>, expiry ${expiry(lot.expiry_norm, lot.expiry_raw)}:
      ${quantity(lot.available_qty)} in stock.
    </div>
    <div class="spaced">
      <label class="field">Reason *<select name="reason_code">${REASONS.map(([code, text]) => html`
        <option value="${code}" ${code === (expired ? "EXPIRED" : "DAMAGED") && "selected"}>${text}</option>`)}</select></label>
      <label class="field">Quantity to remove *<input name="qty" type="number" step="any" min="0" inputmode="decimal" value="${lot.available_qty}"></label>
      <label class="field">Note *<input name="reason" placeholder="What happened?" maxlength="300"></label>
    </div>
    <div class="form-end">
      <span class="muted">Loss: <strong class="tone-red" data-loss>${money(lot.available_qty * lot.purchase_rate)}</strong></span>
      <button type="button" class="btn btn-danger" data-do="save">Write off</button>
    </div>`, { form: true, small: true });
  const field = (name) => dialog.querySelector(`[name="${name}"]`);
  field("qty").addEventListener("input", () => {
    dialog.querySelector("[data-loss]").textContent = money((Number(field("qty").value) || 0) * lot.purchase_rate);
  });
  onActions(dialog, {
    save: async () => {
      const qty = readNumber(field("qty"), "The quantity");
      if (!qty) throw new FormError("Enter how much is removed.", field("qty"));
      if (qty > lot.available_qty) throw new FormError(`Only ${quantity(lot.available_qty)} are in stock.`, field("qty"));
      const reason = field("reason").value.trim();
      if (!reason) throw new FormError("Enter a note, for whoever checks this later.", field("reason"));
      await api(`/api/lots/${lot.lot_id}/write-off`, { method: "POST", body: { qty, reason, reason_code: field("reason_code").value } });
      dialog.close();
      toast(`${quantity(qty)} written off.`);
      dataChanged();
    },
  });
}
