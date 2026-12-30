/** The editable lines of a bill, for new bills and for changing one. */
import { append, fill, html } from "./dom.js";
import { FormError, readNumber } from "./fields.js";
import { expiry, money, quantity } from "./format.js";
import { billTotals, lineAmounts, toRupees } from "./money.js";
import { onActions } from "./ui.js";

const SEARCH_FROM = 12; // with fewer batches, the list is easier to use without a search field
const NUMBERS = { qty: "Qty *", bonus_pct: "Bonus %", mrp: "MRP (₹)", ptr: "PTR (₹) *", discount_pct: "Disc %", gst_pct: "GST %" };

const lotText = (lot) => `${lot.product_name} | Batch ${lot.batch_no || "-"} | Exp ${expiry(lot.expiry_norm, lot.expiry_raw)} | ${quantity(lot.available_qty)} in stock`;

export class BillLines {
  #lots = [];

  /** @param {() => void} onChange called whenever an amount may have changed */
  constructor(container, onChange) {
    this.container = container;
    this.onChange = onChange;
    this.lines = [];
    container.addEventListener("input", (event) => {
      if (event.target.type !== "search") this.#refresh();
    });
    onActions(container, {
      remove: (_data, button) => {
        const card = button.closest(".item-card");
        this.lines = this.lines.filter((line) => line.card !== card);
        card.remove();
        this.#refresh();
        container.dispatchEvent(new Event("change", { bubbles: true }));
      },
    });
  }

  /** The batches that can be chosen: { lot_id, product_name, batch_no, expiry_norm, available_qty, mrp, sale_rate, ... } */
  setLots(lots) {
    const chosen = this.lines.map((line) => this.#lotOf(line));
    this.#lots = lots;
    this.lines.forEach((line, index) => {
      this.#fillLots(line);
      if (chosen[index] && !line.select.value) line.gone = `${chosen[index].product_name}, batch ${chosen[index].batch_no || "-"}`;
    });
    this.#refresh();
  }

  clear() {
    this.lines = [];
    fill(this.container, "");
    this.#refresh();
  }

  get isEmpty() {
    return this.lines.every(({ select, inputs }) => !select.value && !inputs.qty.value);
  }

  add(values = {}) {
    const card = append(this.container, html`
      <div class="item-card">
        <div class="item-card-head">
          <strong class="line-number"></strong>
          <button type="button" class="btn btn-sm btn-danger" data-do="remove">Remove</button>
        </div>
        <div class="item-card-grid">
          <div class="span-full field">
            <label class="field">Product and batch *<select></select></label>
            <input type="search" placeholder="Find a product or batch in this list" aria-label="Find a product or batch" hidden>
          </div>
          ${Object.entries(NUMBERS).map(([name, label]) => html`
            <label class="field">${label}<input name="${name}" type="number" step="any" min="0" inputmode="decimal" placeholder="0" value="${values[name] || (name === "ptr" && values[name])}"></label>`)}
        </div>
        <div class="hint"></div>
        <div class="item-card-foot"><span class="muted">Amount</span><strong class="num" data-amount></strong></div>
      </div>`);
    const line = {
      card,
      select: card.querySelector("select"),
      search: card.querySelector("[type=search]"),
      inputs: Object.fromEntries([...card.querySelectorAll("input[name]")].map((input) => [input.name, input])),
    };
    this.lines.push(line);
    this.#fillLots(line, values.lot_id);
    line.select.addEventListener("change", () => this.#choose(line));
    line.search.addEventListener("input", () => {
      const before = line.select.value;
      this.#fillLots(line, before);
      if (line.select.value !== before) this.#choose(line);
    });
    this.#refresh();
    return line;
  }

  #lotOf(line) {
    return this.#lots.find((lot) => lot.lot_id === Number(line.select.value));
  }

  /** Lists the batches that match the search. A single match is chosen straight away. */
  #fillLots(line, chosen = line.select.value) {
    const words = line.search.value.toLowerCase().split(/\s+/).filter(Boolean);
    const matches = this.#lots.filter((lot) => {
      const text = `${lot.product_name} ${lot.batch_no} ${lot.manufacturer || ""}`.toLowerCase();
      return words.every((word) => text.includes(word));
    });
    const first = !words.length ? "Select…" : matches.length ? `${matches.length} found. Select…` : "Nothing found";
    fill(line.select, html`<option value="">${first}</option>${matches.map((lot) => html`<option value="${lot.lot_id}">${lotText(lot)}</option>`)}`);
    const keep = matches.some((lot) => lot.lot_id === Number(chosen)) ? chosen : "";
    line.select.value = keep || (words.length && matches.length === 1 ? matches[0].lot_id : "");
    line.search.hidden = this.#lots.length < SEARCH_FROM;
  }

  /** The prices of the chosen batch. */
  #choose(line) {
    const lot = this.#lotOf(line);
    line.inputs.mrp.value = lot?.mrp || "";
    line.inputs.ptr.value = lot ? lot.sale_rate || lot.mrp || lot.purchase_rate || "" : "";
    line.inputs.gst_pct.value = lot?.gst_pct || "";
    this.#refresh();
    if (lot && !line.inputs.qty.value) line.inputs.qty.focus();
  }

  /** Amounts and warnings of all lines. Several lines can use the same batch. */
  #refresh() {
    const used = new Map();
    for (const line of this.lines) {
      const lot = this.#lotOf(line);
      const qty = Number(line.inputs.qty.value) || 0;
      if (lot) used.set(lot.lot_id, (used.get(lot.lot_id) ?? 0) + qty);
      const hints = [];
      if (!lot && line.gone) hints.push(`${line.gone} is no longer in stock.`);
      if (lot && used.get(lot.lot_id) > lot.available_qty) hints.push(`Only ${quantity(Math.max(lot.available_qty, 0))} in stock.`);
      if (lot?.expiry_status === "EXPIRED") hints.push(`Expired in ${expiry(lot.expiry_norm)}.`);
      if (lot?.expiry_status === "NEAR_EXPIRY") hints.push(`Expires in ${expiry(lot.expiry_norm)}: tell the party before you bill it.`);
      const [mrp, ptr] = [Number(line.inputs.mrp.value) || 0, Number(line.inputs.ptr.value) || 0];
      if (mrp > 0 && ptr > mrp) hints.push("The PTR is higher than the MRP, which is not allowed.");
      line.card.querySelector(".hint").textContent = hints.join(" ");
      line.card.querySelector("[data-amount]").textContent = money(toRupees(lineAmounts(this.#numbers(line)).total));
    }
    this.onChange();
  }

  #numbers = (line) => Object.fromEntries(Object.keys(NUMBERS).map((name) => [name, line.inputs[name].value]));

  /** The totals of the bill in paise. */
  totals() {
    return billTotals(this.lines.map(this.#numbers));
  }

  /** The lines as they are, for the draft. */
  snapshot() {
    return this.lines.map((line) => ({ lot_id: Number(line.select.value) || null, ...this.#numbers(line) }));
  }

  /** The lines for the server. Lines that were not touched are left out. */
  read() {
    const items = [];
    this.lines.forEach((line, index) => {
      const { select, inputs } = line;
      if (!select.value && !inputs.qty.value && this.lines.length > 1) return;
      if (!select.value) throw new FormError(`Choose the product of item ${index + 1}, or remove the item.`, select);
      const name = this.#lotOf(line).product_name;
      const number = (key, label, empty) => readNumber(inputs[key], `${label} of ${name}`, empty);
      const [qty, ptr] = [number("qty", "Quantity"), number("ptr", "PTR", null)];
      if (!qty) throw new FormError(`Enter the quantity of ${name}.`, inputs.qty);
      if (ptr === null) throw new FormError(`Enter the PTR of ${name}, or 0 if it is free.`, inputs.ptr);
      items.push({
        lot_id: Number(select.value), qty, ptr, mrp: number("mrp", "MRP", null),
        bonus_pct: number("bonus_pct", "Bonus %"), discount_pct: number("discount_pct", "Discount %"), gst_pct: number("gst_pct", "GST %"),
      });
    });
    if (!items.length) throw new FormError("Add at least one item.");
    return items;
  }
}

/** Writes the totals into a box with data-total="gross" and so on. */
export function showTotals(box, totals) {
  for (const cell of box.querySelectorAll("[data-total]")) {
    const key = cell.dataset.total;
    cell.textContent = `${key === "bonus" || key === "discount" ? "- " : ""}${money(toRupees(totals[key]))}`;
  }
}

export const totalsBox = html`
  <div class="totals-box">
    <div class="row"><span>Subtotal</span><span data-total="gross"></span></div>
    <div class="row"><span>Bonus</span><span data-total="bonus"></span></div>
    <div class="row"><span>Discount</span><span data-total="discount"></span></div>
    <div class="row"><span>GST</span><span data-total="tax"></span></div>
    <div class="row grand"><span>Total</span><span data-total="total"></span></div>
  </div>`;

/** The batches of a stock list as BillLines needs them. */
export const lotsOf = (groups) => groups.flatMap((group) => (
  group.lots.map((lot) => ({ ...lot, product_name: group.canonical_name, manufacturer: group.manufacturer }))
));
