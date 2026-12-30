/** A saved bill: view, print, send, payments, refunds, returns, changes and voiding. */
import { api, download, saveOrAsk, withQuery } from "./api.js";
import { BillLines, lotsOf, showTotals, totalsBox } from "./bill-lines.js";
import { fill, html } from "./dom.js";
import { FormError, NameField, readNumber } from "./fields.js";
import { day, money, quantity, today } from "./format.js";
import { shareBill } from "./share.js";
import { ask, onActions, openDialog, toast } from "./ui.js";
import { billBody, billHead, changeLog, joined, section, table } from "./views.js";
import { dataChanged, findByName, namesOf, workspace } from "./workspace.js";

const METHODS = ["Cash", "UPI", "Bank/NEFT", "Cheque", "Card", "Other"].map((method) => [method, method]);

/** @param {object|number} billOrId a complete bill, or the id of one */
export async function openBill(billOrId) {
  let bill = typeof billOrId === "object" ? billOrId : await api(`/api/sales/${billOrId}`);
  const address = `/api/sales/${bill.bill_id}`;
  const dialog = openDialog(bill.bill_number, "");

  function render() {
    fill(dialog.querySelector("h2"), html`${bill.bill_number} ${bill.revision_no > 1 && html`<span class="badge badge-teal">Version ${bill.revision_no}</span>`}`);
    fill(dialog.querySelector(".modal-body"), billView(bill));
  }

  /** The bill has been changed on the server. */
  function changed(updated, message) {
    bill = updated;
    render();
    toast([message, ...(updated.warnings ?? [])].join(" "), updated.warnings?.length > 0);
    dataChanged();
  }

  onActions(dialog, {
    download: () => download(`${address}/pdf`, "Preparing the PDF…"),
    share: () => shareBill(bill),
    edit: () => openEdit(bill, changed),
    giveBack: () => openReturn(bill, changed),
    pay: () => ask({
      title: "Payment received", confirm: "Save payment", fields: moneyFields(bill.balance_due),
      save: async (values) => {
        const updated = await saveOrAsk(`${address}/payments`, { ...values, amount: Number(values.amount) }, {
          code: "excess_payment", flag: "allow_excess", title: "More than what is due?", confirm: "The party really paid this",
        });
        if (!updated) return false;
        changed(updated, "Payment saved.");
        return true;
      },
    }),
    refund: () => ask({
      title: "Money given back", text: `${money(bill.refund_due)} is due back to ${bill.party_name}.`, confirm: "Save refund",
      fields: moneyFields(bill.refund_due),
      save: async (values) => changed(
        await api(`${address}/refunds`, { method: "POST", body: { ...values, amount: Number(values.amount) } }), "Refund saved.",
      ),
    }),
    reverse: ({ id }) => ask({
      title: "Reverse this entry?", text: "It stays in the list, together with an opposite entry that cancels it.", confirm: "Reverse", danger: true,
      fields: [{ name: "reason", label: "Why?", required: true, placeholder: "e.g. cheque bounced, entered twice" }],
      save: async (values) => changed(await api(`${address}/payments/${id}/reverse`, { method: "POST", body: values }), "Entry reversed."),
    }),
    cancel: () => ask({
      title: `Void ${bill.bill_number}?`, confirm: "Void the bill", danger: true,
      text: joined("The goods go back into stock. The bill stays in the register, marked as void.", bill.amount_paid > 0 && `${money(bill.amount_paid)} will be due back to the party.`),
      fields: [{ name: "reason", label: "Why?", required: true }],
      save: async (values) => changed(await api(`${address}/void`, { method: "POST", body: values }), "Bill voided."),
    }),
  });
  render();
}

function moneyFields(amount) {
  return [
    { name: "amount", label: "Amount (₹)", type: "number", value: amount || "", required: true },
    { name: "date", label: "Date", type: "date", value: today(), required: true },
    { name: "method", label: "Method", options: METHODS },
    { name: "reference", label: "Reference / UTR", placeholder: "Optional" },
    { name: "note", label: "Note", placeholder: "Optional" },
  ];
}

function billView(bill) {
  const button = (action, label, look = "") => html`<button type="button" class="btn btn-sm ${look}" data-do="${action}">${label}</button>`;
  const canReturn = !bill.is_void && bill.items.some((item) => item.returnable_qty > 0);
  return html`
    ${billHead(bill)}
    <div class="record-actions">
      <a class="btn btn-primary btn-sm" href="/api/sales/${bill.bill_id}/pdf" target="_blank" rel="noopener">Print</a>
      ${button("download", "Download PDF")}
      ${button("share", "WhatsApp", "btn-whatsapp")}
      ${canReturn && button("giveBack", "Return goods")}
      ${!bill.is_void && !bill.credit_notes.length && button("edit", "Edit", "btn-soft")}
      ${!bill.is_void && button("cancel", "Void", "btn-danger")}
    </div>
    ${billBody(bill)}
    ${section("Payments", bill.payments.length === 0 ? html`<div class="muted">No payments yet.</div>` : table([
      ["Date", (entry) => day(entry.date)],
      ["Method", (entry) => joined(entry.kind === "refund" && "Refund", entry.is_reversal && "Reversal", entry.method)],
      ["Note", (entry) => joined(entry.reference, entry.note) || "-"],
      ["By", (entry) => entry.recorded_by || "-"],
      ["Amount", (entry) => html`<strong>${money(entry.amount)}</strong>`, "num"],
      ["Paid so far", (entry) => money(entry.running_paid), "num"],
      ["Due", (entry) => money(entry.running_due), "num"],
      ["", (entry) => (entry.is_reversed ? html`<span class="muted">Reversed</span>` : !entry.is_reversal && html`
        <button type="button" class="btn btn-sm" data-do="reverse" data-id="${entry.payment_id}">Reverse</button>`)],
    ], bill.payments, (entry) => (entry.is_reversal ? "row-reversal" : "")), html`
      <span class="toolbar-group">
        ${!bill.is_void && button("pay", "+ Payment", "btn-soft")}
        ${bill.refund_due > 0 && button("refund", "Refund", "btn-soft")}
      </span>`)}
    ${section("Changes", changeLog(bill.modification_log))}`;
}

// ---------- Returns ----------

function openReturn(bill, changed) {
  const items = bill.items.filter((item) => item.returnable_qty > 0);
  const dialog = openDialog(`Goods returned on ${bill.bill_number}`, html`
    <div class="item-cards">${items.map((item) => html`
      <div class="item-card" data-item="${item.sale_item_id}">
        <div class="item-card-head">
          <strong>${item.product_name_snapshot} <span class="mono muted">${item.batch_no_snapshot}</span></strong>
          <span class="badge">At most ${quantity(item.returnable_qty)}</span>
        </div>
        <div class="grid grid-2">
          <label class="field">Quantity returned<input name="qty" type="number" step="any" min="0" inputmode="decimal" placeholder="0"></label>
          <label class="field">Condition<select name="condition">
            <option value="SALEABLE">Can be sold (back to stock)</option>
            <option value="DAMAGED">Damaged (written off)</option>
            <option value="EXPIRED">Expired (written off)</option>
          </select></label>
        </div>
      </div>`)}</div>
    <div class="spaced"><label class="field">Reason *<input name="reason" placeholder="e.g. unsold, damaged, near expiry" maxlength="300"></label></div>
    <div class="form-end"><button type="button" class="btn btn-primary" data-do="save">Issue credit note</button></div>`, { form: true });
  const reason = dialog.querySelector("[name=reason]");
  onActions(dialog, {
    save: async () => {
      const returned = items.map((item) => {
        const card = dialog.querySelector(`[data-item="${item.sale_item_id}"]`);
        const input = card.querySelector("[name=qty]");
        const qty = readNumber(input, `Quantity of ${item.product_name_snapshot}`);
        if (qty > item.returnable_qty) throw new FormError(`At most ${quantity(item.returnable_qty)} of ${item.product_name_snapshot} can come back.`, input);
        return { sale_item_id: item.sale_item_id, qty, condition: card.querySelector("[name=condition]").value };
      }).filter((item) => item.qty > 0);
      if (!returned.length) throw new FormError("Enter how much came back.", dialog.querySelector("[name=qty]"));
      if (!reason.value.trim()) throw new FormError("Enter the reason.", reason);
      const updated = await api(`/api/sales/${bill.bill_id}/returns`, { method: "POST", body: { items: returned, reason: reason.value.trim() } });
      dialog.close();
      changed(updated, `Credit note ${updated.credit_notes.at(-1).cn_number} issued.`);
    },
  });
}

// ---------- Changing a bill ----------

async function openEdit(bill, changed) {
  const groups = await api(withQuery("/api/inventory", { stockist_id: bill.stockist_id, include_zero: "true" }));
  const onBill = new Map();
  for (const item of bill.items) onBill.set(item.lot_id, (onBill.get(item.lot_id) ?? 0) + item.qty);
  // What is on the bill is free again for the new version. Other batches must have been in date on that day.
  const lots = lotsOf(groups)
    .map((lot) => ({ ...lot, available_qty: lot.available_qty + (onBill.get(lot.lot_id) ?? 0) }))
    .filter((lot) => onBill.has(lot.lot_id) || (lot.available_qty > 0 && (!lot.expiry_norm || lot.expiry_norm >= bill.bill_date.slice(0, 7))));

  const dialog = openDialog(`Edit ${bill.bill_number}`, html`
    <div class="grid grid-2">
      <label class="field" data-party>Party *</label>
      <label class="field">Clinic / firm / place<input name="party_clinic" value="${bill.party_clinic}" maxlength="300"></label>
      <label class="field">Party WhatsApp<input name="party_phone" type="tel" value="${bill.party_phone}" maxlength="100"></label>
      <label class="field">Date *<input name="bill_date" type="date" value="${bill.bill_date}"></label>
      <label class="field">Tax type<select name="tax_mode">
        <option value="INTRA">CGST + SGST (same state)</option>
        <option value="INTER" ${bill.tax_mode === "INTER" && "selected"}>IGST (other state)</option>
      </select></label>
      <label class="field">Notes<input name="notes" value="${bill.notes}" maxlength="4000"></label>
    </div>
    <div class="toolbar"><strong>Items</strong><button type="button" class="btn btn-sm btn-soft" data-do="add">+ Add item</button></div>
    <div class="item-cards" data-lines></div>
    ${totalsBox}
    <label class="field">What was changed, and why? *<input name="reason" maxlength="300"></label>
    <div class="form-end"><button type="button" class="btn btn-primary" data-do="save">Save changes</button></div>`, { form: true });

  const field = (name) => dialog.querySelector(`[name="${name}"]`);
  const party = new NameField(dialog.querySelector("[data-party]"), {
    names: () => namesOf(workspace.parties), choose: "Select party…", add: "+ New party…",
    onChange: (name) => {
      const known = findByName(workspace.parties, name);
      if (known) [field("party_clinic").value, field("party_phone").value] = [known.clinic_name, known.phone];
    },
  });
  party.value = bill.party_name;
  const lines = new BillLines(dialog.querySelector("[data-lines]"), () => showTotals(dialog, lines.totals()));
  lines.setLots(lots);
  for (const item of bill.items) lines.add({ ...item, mrp: item.mrp_snapshot });

  onActions(dialog, {
    add: () => lines.add().select.focus(),
    save: async () => {
      if (!party.value) throw new FormError("Select or enter the party.", party.field);
      if (!field("bill_date").value) throw new FormError("Enter the date of the bill.", field("bill_date"));
      const items = lines.read();
      if (!field("reason").value.trim()) throw new FormError("Enter what was changed, and why.", field("reason"));
      const texts = Object.fromEntries(["party_clinic", "party_phone", "bill_date", "tax_mode", "notes", "reason"].map((name) => [name, field(name).value.trim()]));
      const updated = await api(`/api/sales/${bill.bill_id}`, {
        method: "PUT", body: { ...texts, party_name: party.value, items, expected_revision_no: bill.revision_no }, label: "Saving the bill…",
      });
      dialog.close();
      changed(updated, "Changes saved.");
    },
  });
}
