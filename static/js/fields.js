/** Form fields: reading numbers, lists to choose from, and names that can be chosen or typed. */
import { fill, html } from "./dom.js";
import { nameKey } from "./workspace.js";

const TYPE_NEW = " new "; // never the name of anything, because names are trimmed

/** Something in a form is missing or wrong; `field` gets the focus. */
export class FormError extends Error {
  expected = true;

  constructor(message, field = null) {
    super(message);
    this.field = field;
  }
}

/** The number in a field, or `empty` if there is nothing. What is not a number is never taken for 0. */
export function readNumber(input, label, empty = 0) {
  if (input.validity.badInput) throw new FormError(`${label} is not a number.`, input);
  if (input.value.trim() === "") return empty;
  const number = Number(input.value);
  if (!(number >= 0)) throw new FormError(`${label} cannot be negative.`, input);
  return number;
}

/** Fills a list and keeps the current choice if it still exists. Options: [[value, text], ...] */
export function fillSelect(select, options, first = "") {
  const current = select.value;
  fill(select, html`${first && html`<option value="">${first}</option>`}${options.map(([value, text]) => html`<option value="${value}">${text}</option>`)}`);
  select.value = current;
  if (select.selectedIndex < 0) select.selectedIndex = 0;
}

/** A known name from a list, or a new one that is typed. Adds its two controls to the given label. */
export class NameField {
  /**
   * @param {HTMLElement} label
   * @param {object} options `names()` returns the known names in groups: [{ label, names }]
   */
  constructor(label, { names, choose, add, onChange = () => {} }) {
    this.names = names;
    this.choose = choose;
    this.add = add;
    this.select = document.createElement("select");
    this.input = document.createElement("input");
    Object.assign(this.input, { placeholder: add.replace(/^\+ /, "").replace("…", " name"), maxLength: 200, hidden: true });
    label.append(this.select, this.input);
    this.select.addEventListener("change", () => {
      this.input.hidden = this.select.value !== TYPE_NEW;
      if (!this.input.hidden) this.input.focus();
      onChange(this.value);
    });
    this.input.addEventListener("change", () => onChange(this.value));
    this.value = "";
  }

  get value() {
    return this.select.value === TYPE_NEW ? this.input.value.trim() : this.select.value;
  }

  set value(name) {
    const groups = this.names();
    const known = groups.flatMap((group) => group.names).find((other) => nameKey(other) === nameKey(name));
    const options = (names) => names.map((text) => html`<option value="${text}">${text}</option>`);
    fill(this.select, html`
      <option value="">${this.choose}</option>
      ${groups.map(({ label, names }) => (label ? html`<optgroup label="${label}">${options(names)}</optgroup>` : options(names)))}
      <option value="${TYPE_NEW}">${this.add}</option>`);
    const isNew = !known && Boolean(nameKey(name));
    this.select.value = isNew ? TYPE_NEW : known ?? "";
    this.input.value = isNew ? name : "";
    this.input.hidden = !isNew;
  }

  /** The known names have changed. */
  refresh() {
    if (this.input !== document.activeElement) this.value = this.value;
  }

  /** The control that is visible, for error messages. */
  get field() {
    return this.input.hidden ? this.select : this.input;
  }
}

// ---------- For all number fields ----------

/** The wheel would change the number in the field that has the focus instead of scrolling the page. */
document.addEventListener("wheel", (event) => {
  if (event.target.type === "number" && event.target === document.activeElement) event.target.blur();
}, { passive: true });

/** Typing replaces the number, so that a 0 does not turn 5 into 05. */
document.addEventListener("focusin", (event) => {
  if (event.target.type === "number") event.target.select();
});
