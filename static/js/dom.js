/** Finding elements, and building markup in which every value is escaped. */

export const $ = (id) => document.getElementById(id);

class Markup {
  constructor(text) {
    this.text = text;
  }
}

const ENTITIES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

function toText(value) {
  if (value instanceof Markup) return value.text;
  if (Array.isArray(value)) return value.map(toText).join("");
  if (value === null || value === undefined || value === false) return "";
  return String(value).replace(/[&<>"']/g, (char) => ENTITIES[char]);
}

/** html`<b>${name}</b>`: values are escaped, except other html`...` parts and lists of them. */
export function html(strings, ...values) {
  return new Markup(strings.reduce((text, part, index) => text + toText(values[index - 1]) + part));
}

export function fill(element, content) {
  element.innerHTML = toText(content);
}

/** Adds content at the end and returns the new element. */
export function append(element, content) {
  element.insertAdjacentHTML("beforeend", toText(content));
  return element.lastElementChild;
}
