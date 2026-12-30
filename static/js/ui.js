/** Messages, progress, dialogs and buttons. */
import { $, append, html } from "./dom.js";

/** An open dialog covers everything outside of it, so messages have to be inside. */
const topmost = () => [...document.querySelectorAll("dialog[open]")].at(-1) ?? document.body;

// ---------- Messages ----------

let toastTimer;

export function toast(message, isError = false) {
  const box = $("toast");
  topmost().append(box);
  box.textContent = message;
  box.classList.toggle("error", isError);
  box.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove("show"), isError ? Math.max(5000, message.length * 70) : 3200);
}

/** Tells the user what went wrong. Errors that are not `expected` are mistakes in this program. */
export function showError(error) {
  if (!error.expected) console.error(error);
  if (error.field) {
    error.field.setAttribute("aria-invalid", "true");
    error.field.addEventListener("input", () => error.field.removeAttribute("aria-invalid"), { once: true });
    error.field.focus();
  }
  toast(error.expected ? error.message : "Something went wrong on this page. Reload it, then try again.", true);
}

// ---------- Progress ----------

let running = 0;
let covering = 0;

/** Shows that something is going on until the returned function is called. A label also covers the page. */
export function busy(label = "") {
  running += 1;
  $("progress").classList.add("active");
  if (label) {
    covering += 1;
    topmost().append($("cover"));
    $("coverText").textContent = label;
    $("cover").hidden = false;
  }
  return () => {
    running -= 1;
    if (!running) $("progress").classList.remove("active");
    if (label) covering -= 1;
    if (!covering) $("cover").hidden = true;
  };
}

// ---------- Dialogs ----------

/**
 * Opens a dialog, on top of others if there are any. Its `close()` removes it.
 * With `form`, the user is asked before typed changes are thrown away.
 */
export function openDialog(title, content, { form = false, small = false } = {}) {
  const dialog = append(document.body, html`
    <dialog class="${small && "small-dialog"}" aria-label="${title}">
      <div class="modal-head">
        <h2>${title}</h2>
        <button type="button" class="btn btn-sm" data-close>${form ? "Cancel" : "Close"}</button>
      </div>
      <div class="modal-body">${content}</div>
    </dialog>`);
  let changed = false;
  let pressedOutside = false;

  async function leave() {
    if (form && changed && !(await ask({ title: "Discard your changes?", confirm: "Discard", danger: true }))) return;
    dialog.close();
  }

  dialog.addEventListener("input", () => { changed = true; });
  dialog.addEventListener("pointerdown", (event) => { pressedOutside = event.target === dialog; });
  dialog.addEventListener("click", (event) => {
    // Selecting text and letting go outside is not a click on the background.
    if (event.target.closest("[data-close]") || (event.target === dialog && pressedOutside)) leave();
  });
  dialog.addEventListener("cancel", (event) => { // Escape, or "back" on a phone
    if (event.target !== dialog) return;
    event.preventDefault();
    leave();
  });
  dialog.addEventListener("close", () => discard(dialog));
  dialog.showModal();
  return dialog;
}

function discard(dialog) {
  topmost().append($("toast"), $("cover"));
  dialog.remove();
}

/**
 * Asks a question. Resolves to the values of the fields, or to null if the user decides against it.
 * Fields: { name, label, type, value, placeholder, options, required }
 * With `save(values, form)`, the dialog stays open until saving has worked, or as long as it returns false.
 */
export function ask({ title, text = "", fields = [], confirm = "OK", cancel = "Cancel", danger = false, save = () => true }) {
  return new Promise((resolve) => {
    let answer = null;
    const dialog = append(document.body, html`
      <dialog class="small-dialog" aria-label="${title}">
        <div class="modal-head"><h2>${title}</h2></div>
        <form class="modal-body">
          ${text && html`<p class="question">${text}</p>`}
          <div class="spaced">${fields.map(askField)}</div>
          <div class="form-end">
            <button type="button" class="btn" data-close>${cancel}</button>
            <button type="submit" class="btn ${danger ? "btn-danger" : "btn-primary"}">${confirm}</button>
          </div>
        </form>
      </dialog>`);
    dialog.querySelector("form").addEventListener("submit", (event) => {
      event.preventDefault();
      const values = Object.fromEntries(new FormData(event.target));
      run(dialog.querySelector("[type=submit]"), async () => {
        if ((await save(values, event.target)) === false) return;
        answer = values;
        dialog.close();
      });
    });
    dialog.querySelector("[data-close]").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => {
      discard(dialog);
      resolve(answer);
    });
    dialog.showModal();
  });
}

function askField({ name, label, type = "text", value = "", placeholder = "", options = null, required = false }, index) {
  const control = options
    ? html`<select name="${name}">${options.map(([key, text]) => html`<option value="${key}" ${key === value && "selected"}>${text}</option>`)}</select>`
    : html`<input name="${name}" type="${type}" value="${value}" placeholder="${placeholder}" maxlength="300"
        ${type === "number" && html`step="any" min="0" inputmode="decimal"`} ${required && "required"} ${index === 0 && "autofocus"}>`;
  return html`<label class="field">${label}${required && " *"}${control}</label>`;
}

// ---------- Buttons ----------

const working = new WeakSet();

/** Runs `work`, unless something is still running in the same `scope`, and shows what goes wrong. */
export async function run(button, work, scope = button) {
  if (working.has(scope)) return;
  working.add(scope);
  button.dataset.busy = "1";
  try {
    await work();
  } catch (error) {
    showError(error);
  } finally {
    working.delete(scope);
    delete button.dataset.busy;
  }
}

export function onClick(id, work) {
  const button = $(id);
  button.addEventListener("click", () => run(button, work));
}

/**
 * Buttons inside changing content: <button data-do="edit" data-id="5"> calls handlers.edit({ do, id }, button).
 * One at a time in each container: a second tap, on whatever button, must not open two dialogs while the first one loads.
 */
export function onActions(container, handlers) {
  container.addEventListener("click", (event) => {
    const button = event.target.closest("[data-do]");
    const handler = button && handlers[button.dataset.do];
    if (handler) run(button, () => handler(button.dataset, button), container);
  });
}

/** For overlapping requests: only the latest one is shown, whichever is answered first. */
export function latestOnly() {
  let newest = 0;
  return async (load, show) => {
    newest += 1;
    const mine = newest;
    try {
      const result = await load();
      if (mine === newest) show(result);
    } catch (error) {
      if (mine === newest) throw error;
    }
  };
}

/** Waits until nothing has been typed for a moment. */
export function whenIdle(work, delay = 250) {
  let timer;
  return () => {
    clearTimeout(timer);
    timer = setTimeout(() => work().catch(showError), delay);
  };
}
