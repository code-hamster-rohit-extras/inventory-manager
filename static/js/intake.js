/** Intake: a supplier's bill is typed in or read by AI, checked, and saved as stock. */
import { api, saveOrAsk } from "./api.js";
import { $, append, fill, html } from "./dom.js";
import { Draft } from "./drafts.js";
import { FormError, NameField, readNumber } from "./fields.js";
import { day, expiry, money, plural, quantity, today } from "./format.js";
import { lineAmounts, toRupees } from "./money.js";
import { attachments, extension, isAccepted, shrink, uploadAddress } from "./photos.js";
import { ask, onActions, onClick, openDialog, showError, toast } from "./ui.js";
import { badge, emptyState, extraFields, fact, fillList, joined, section, table } from "./views.js";
import { dataChanged, findByName, loadStatus, namesOf, onLists, productNames, workspace } from "./workspace.js";

const MB = 1024 * 1024;
const HEADER = { bill_no: "intakeBillNo", bill_date: "intakeDate", document_type: "intakeType", grand_total: "intakeTotal", notes: "intakeNotes" };
const NUMBERS = {
  qty: "Quantity", free_qty: "Free quantity", purchase_rate: "Buy rate", mrp: "MRP", sale_rate: "PTR", discount_pct: "Discount %", gst_pct: "GST %",
  line_total: "Line total",
};

/** What the form contains besides its fields. */
let source = {};
/** The lines of the form: { card, product, inputs, item }. */
let lines = [];

const company = new NameField($("intakeCompany"), {
  names: () => namesOf(workspace.companies), choose: "Select company…", add: "+ New company…",
  onChange: () => lines.forEach((line) => line.product.refresh()),
});
const stockist = new NameField($("intakeStockist"), { names: () => namesOf(workspace.stockists), choose: "Select stockist…", add: "+ New stockist…" });

// ---------- The form ----------

/** Shows a bill in the form. `source` says where it comes from: { entry_mode, ai_provider, ai_model, extra_fields, staged, alerts }. */
function openForm(bill = {}, from = {}) {
  source = { entry_mode: "MANUAL", ai_provider: "", ai_model: "", extra_fields: {}, staged: [], alerts: [], ...from };
  const isAi = source.entry_mode === "AI";
  $("intakeTitle").textContent = isAi ? "Check and Save" : "Add Manually";
  $("intakeMode").textContent = isAi ? "Read by AI" : "Manual";
  company.value = bill.company_name;
  stockist.value = bill.stockist_name;
  const values = { bill_date: isAi ? "" : today(), document_type: "manual", ...bill };
  for (const [name, id] of Object.entries(HEADER)) $(id).value = values[name] || "";
  if (!$("intakeType").value) $("intakeType").value = "mixed";
  fill($("intakeExtra"), extraFields(source.extra_fields));
  fill($("intakeAlerts"), source.alerts.map((text) => html`<div class="banner banner-warn">${text}</div>`));
  showStaged();
  lines = [];
  fill($("intakeLines"), "");
  (bill.items?.length ? bill.items : [{}]).forEach(addLine);
  showSum();
}

function showStaged() {
  fill($("intakePhotos"), attachments(source.staged, (item) => item.preview_url));
  $("intakePhotos").hidden = !source.staged.length;
  $("intakeLayout").classList.toggle("split-review", source.staged.length > 0);
}

const numberInput = (item, name, label) => html`
  <label class="field">${label}<input name="${name}" type="number" step="any" min="0" inputmode="decimal" placeholder="0" value="${item[name] || ""}"></label>`;
const textInput = (item, name, label, placeholder = "") => html`
  <label class="field">${label}<input name="${name}" value="${item[name]}" placeholder="${placeholder}" maxlength="200"></label>`;

function addLine(item = {}) {
  const card = append($("intakeLines"), html`
    <div class="item-card">
      <div class="item-card-head">
        <span class="toolbar-group"><strong class="line-number"></strong>${item.confidence && badge(item.confidence, `${item.confidence} confidence`)}</span>
        <button type="button" class="btn btn-sm btn-danger" data-do="remove">Remove</button>
      </div>
      <div class="item-card-grid">
        <label class="field span-full">Product *</label>
        ${textInput(item, "batch_no", "Batch", "Batch")}
        ${textInput(item, "expiry_date", "Expiry", "MM/YYYY")}
        ${numberInput(item, "qty", "Qty *")}
        ${numberInput(item, "free_qty", "Free")}
        ${numberInput(item, "purchase_rate", "Buy rate")}
        ${numberInput(item, "mrp", "MRP")}
        ${numberInput(item, "sale_rate", "PTR (if not the MRP)")}
        ${numberInput(item, "discount_pct", "Disc %")}
        ${numberInput(item, "gst_pct", "GST %")}
        ${numberInput(item, "line_total", "Line total")}
        ${textInput(item, "hsn_code", "HSN", "Optional")}
        ${textInput(item, "pack_size", "Pack", "Optional")}
      </div>
      ${item.warnings?.length > 0 && html`<div class="hint">${item.warnings.join(" ")}</div>`}
      ${extraFields(item.extra_fields)}
    </div>`);
  const inputs = Object.fromEntries([...card.querySelectorAll("input[name]")].map((input) => [input.name, input]));
  let before = null;
  const product = new NameField(card.querySelector(".span-full"), {
    names: () => productNames(company.value), choose: "Select product…", add: "+ New product…",
    onChange: (name) => {
      const known = findByName(workspace.products, name);
      for (const key of ["hsn_code", "pack_size"]) { // unless they were typed
        if (!inputs[key].value || inputs[key].value === before?.[key]) inputs[key].value = known?.[key] ?? "";
      }
      before = known;
    },
  });
  product.value = item.product_name;
  const line = { card, product, inputs, item };
  lines.push(line);
  for (const name of ["qty", "purchase_rate", "discount_pct", "gst_pct"]) {
    inputs[name].addEventListener("input", () => {
      const { total } = lineAmounts({
        qty: inputs.qty.value, ptr: inputs.purchase_rate.value, discount_pct: inputs.discount_pct.value, gst_pct: inputs.gst_pct.value,
      });
      if (total > 0n) inputs.line_total.value = toRupees(total);
    });
  }
  return line;
}

/** Compares the lines with the total on the bill: a forgotten line or a wrong digit shows up here. */
function showSum() {
  const sum = lines.reduce((total, { inputs }) => total + (Number(inputs.line_total.value) || 0), 0);
  const difference = Math.abs(sum - Number($("intakeTotal").value));
  const differs = sum > 0 && Number($("intakeTotal").value) > 0 && difference >= 1;
  $("intakeSum").textContent = sum > 0 ? `Lines add up to ${money(sum)}${differs ? `, ${money(difference)} ${sum > Number($("intakeTotal").value) ? "more" : "less"} than the bill total` : ""}` : "";
  $("intakeSum").classList.toggle("tone-amber", differs);
}

const isUntouched = ({ product, inputs }) => !product.value && Object.values(inputs).every((input) => !input.value && !input.validity.badInput);

/** The form as it is, for the draft; null if nothing has been typed. */
function snapshot() {
  const typed = lines.filter((line) => !isUntouched(line));
  const header = Object.fromEntries(Object.entries(HEADER).map(([name, id]) => [name, $(id).value]));
  if (!typed.length && !source.staged.length && !company.value && !stockist.value && !header.bill_no && !header.grand_total && !header.notes) return null;
  return {
    source,
    bill: {
      ...header,
      company_name: company.value,
      stockist_name: stockist.value,
      items: typed.map(({ product, inputs, item }) => ({
        ...item, product_name: product.value, ...Object.fromEntries(Object.entries(inputs).map(([name, input]) => [name, input.value])),
      })),
    },
  };
}

const draft = new Draft("intake", $("intakeCard"), snapshot);

function startNew() {
  draft.clear();
  openForm();
}

const mayReplaceForm = async () => !snapshot() || Boolean(await ask({
  title: "Discard this form?", text: "What you have entered there is not saved yet.", confirm: "Discard", danger: true,
}));

// ---------- Saving ----------

function readLine({ product, inputs, item }, index) {
  const name = product.value;
  if (!name) throw new FormError(`Choose the product of item ${index + 1}, or remove the item.`, product.field);
  const numbers = Object.fromEntries(Object.entries(NUMBERS).map(([key, label]) => [key, readNumber(inputs[key], `${label} of ${name}`)]));
  if (numbers.qty + numbers.free_qty <= 0) throw new FormError(`Enter the quantity of ${name}.`, inputs.qty);
  const texts = Object.fromEntries(["batch_no", "expiry_date", "hsn_code", "pack_size"].map((key) => [key, inputs[key].value.trim()]));
  return { product_name: name, manufacturer: item.manufacturer || company.value, ...texts, ...numbers, extra_fields: item.extra_fields ?? {} };
}

async function save() {
  if (!stockist.value) throw new FormError("Choose or enter the stockist.", stockist.field);
  if (!$("intakeDate").value) throw new FormError("Enter the date of the bill.", $("intakeDate"));
  const grandTotal = readNumber($("intakeTotal"), "Bill total");
  const items = lines.map((line, index) => (isUntouched(line) ? null : readLine(line, index))).filter(Boolean);
  if (!items.length) throw new FormError("Add at least one product.", lines[0]?.product.field);
  const { entry_mode, ai_provider, ai_model, extra_fields, staged } = source;
  const saved = await saveOrAsk("/api/intake/commit", {
    entry_mode, ai_provider, ai_model, extra_fields,
    company_name: company.value,
    stockist_name: stockist.value,
    bill_no: $("intakeBillNo").value.trim(),
    bill_date: $("intakeDate").value,
    document_type: $("intakeType").value,
    grand_total: grandTotal,
    notes: $("intakeNotes").value.trim(),
    staging_tokens: staged.map((file) => file.token),
    items,
  }, { code: "duplicate_bill", flag: "allow_duplicate", title: "This bill is already saved", confirm: "Add it again", label: "Saving stock…" });
  if (!saved) return;
  startNew();
  clearSelected();
  openUpload(false);
  toast(["Saved.", `${plural(items.length, "item")} added to the stock.`, ...saved.warnings].join(" "), saved.warnings.length > 0);
  dataChanged();
}

// ---------- Photos, PDF and text to read ----------

/** { file, address } of what has been chosen. Photos are already small here, or many of them would not fit into a phone's memory. */
let selected = [];
let adding = Promise.resolve();

function addFiles(files) {
  const chosen = [...files];
  adding = adding.then(async () => {
    for (const file of chosen) {
      if (!isAccepted(file)) {
        toast(`“${file.name}” cannot be read. Use photos, PDF or text files.`, true);
      } else if (selected.length >= workspace.limits.upload_files) {
        toast(`At most ${workspace.limits.upload_files} files can be read at once.`, true);
        break;
      } else {
        const small = await shrink(file);
        selected.push({ file: small, address: URL.createObjectURL(small) });
        showSelected();
      }
    }
  });
  return adding.catch(showError);
}

function showSelected() {
  fill($("uploadFiles"), selected.map(({ file, address }, index) => (/^image\/(?!hei)/.test(file.type)
    ? html`<div class="photo">
        <button type="button" data-zoom="${address}" title="${file.name}"><img src="${address}" alt="${file.name}"></button>
        <button type="button" class="remove" data-do="drop" data-index="${index}" aria-label="Remove ${file.name}">×</button>
      </div>`
    : html`<div class="file-chip"><strong>${extension(file.name)}</strong><span>${file.name}</span>
        <button type="button" data-do="drop" data-index="${index}" aria-label="Remove ${file.name}">×</button></div>`)));
  $("btnUploadClear").hidden = !selected.length && !$("uploadText").value;
}

function clearSelected() {
  selected.forEach(({ address }) => URL.revokeObjectURL(address));
  selected = [];
  $("uploadText").value = "";
  showSelected();
}

async function extract() {
  await adding;
  const note = $("uploadText").value.trim();
  if (!selected.length && !note) throw new FormError("Add a photo, a PDF or some text first.", $("uploadText"));
  const size = selected.reduce((sum, { file }) => sum + file.size, 0);
  const limit = workspace.limits.upload_bytes;
  if (size > limit) {
    throw new FormError(`These files have ${(size / MB).toFixed(1)} MB. At most ${(limit / MB).toFixed(1)} MB can be sent at once, so read the bill in two parts.`);
  }
  if (!(await mayReplaceForm())) return;
  const body = new FormData();
  selected.forEach(({ file }) => body.append("files", file));
  if (note) body.append("text", note);
  try {
    const result = await api("/api/intake/extract", { method: "POST", body, label: "Reading the bill. This can take a minute…" });
    const { extracted, staged_images: staged, duplicates, warnings } = result;
    const known = duplicates.map((doc) => (
      `Bill ${doc.bill_no} of ${doc.company_name || doc.stockist_name} dated ${day(doc.bill_date)} is already saved. Saving it again adds its stock twice.`
    ));
    openForm(extracted, {
      entry_mode: "AI", ai_provider: extracted.ai_provider, ai_model: extracted.ai_model, extra_fields: extracted.extra_fields, staged,
      alerts: [...known.slice(0, 1), ...extracted.review_flags, ...warnings],
    });
    toast("Compare every line with the bill, then save.");
  } catch (error) {
    if (!error.details?.staged_images?.length) throw error;
    openForm({}, { staged: error.details.staged_images }); // typed by hand, with the photos attached
    showError(error);
  }
  draft.saveSoon();
  $("intakeCard").scrollIntoView({ behavior: "smooth", block: "start" });
}

function openUpload(open) {
  $("uploadZone").hidden = !open;
  $("btnUploadToggle").setAttribute("aria-expanded", open);
  if (open) $("uploadZone").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

// ---------- Saved bills ----------

const documentCard = (doc) => html`
  <div class="record-card">
    <div class="record-top">
      <div>
        <div class="record-title">${doc.company_name || "-"} → ${doc.stockist_name}</div>
        <div class="muted mono">${doc.bill_no || "No bill no."}</div>
      </div>
      ${badge(doc.entry_mode)}
    </div>
    <div class="facts">
      ${fact("Date", day(doc.bill_date))}
      ${fact("Items", quantity(doc.item_count))}
      ${fact("Photos", quantity(doc.image_count))}
      ${fact("Total", html`<strong>${money(doc.grand_total)}</strong>`)}
    </div>
    <div class="record-actions"><button type="button" class="btn btn-sm" data-do="view" data-id="${doc.doc_id}">View</button></div>
  </div>`;

async function openDocument({ id }) {
  const doc = await api(`/api/intake/documents/${id}`);
  openDialog(`Bill ${doc.bill_no || "without number"}`, html`
    <div class="facts">
      ${fact("Company", html`<strong>${doc.company_name || "-"}</strong>`)}
      ${fact("Stockist", html`<strong>${doc.stockist_name}</strong>`)}
      ${fact("Date", day(doc.bill_date))}
      ${fact("Total", html`<strong>${money(doc.grand_total)}</strong>`)}
      ${fact("Entered", joined(doc.entry_mode === "AI" ? "Read by AI" : "By hand", doc.document_type.replaceAll("_", " ")))}
      ${doc.notes && fact("Notes", doc.notes)}
    </div>
    ${extraFields(doc.extra_fields)}
    ${attachments(doc.images, uploadAddress)}
    ${section(plural(doc.items.length, "item"), table([
      ["Product", (item) => item.product_name_raw],
      ["Batch", (item) => html`<span class="mono">${item.batch_no || "-"}</span>`],
      ["Expiry", (item) => expiry(item.expiry_norm, item.expiry_raw)],
      ["Qty", (item) => `${quantity(item.qty)}${item.free_qty > 0 ? ` + ${quantity(item.free_qty)} free` : ""}`, "num"],
      ["Buy rate", (item) => money(item.purchase_rate), "num"],
      ["MRP", (item) => money(item.mrp), "num"],
      ["Total", (item) => money(item.line_total), "num"],
    ], doc.items))}`);
}

// ---------- Set-up ----------

export async function show() {
  const [documents, status] = await Promise.all([api("/api/intake/documents"), loadStatus()]);
  fillList("documentList", documents, (shown) => shown.map(documentCard), { empty: emptyState("No intake yet", "Upload a bill, or add one by hand.") });
  $("kpiProducts").textContent = quantity(status.stats.active_products);
  $("kpiBills").textContent = quantity(status.stats.sales_count);
  $("kpiBilled").textContent = money(status.stats.total_billed);
  $("kpiDue").textContent = money(status.stats.total_due);
}

/** Called once, when the user and the lists are known. */
export function start() {
  const kept = draft.load();
  if (kept?.bill) openForm(kept.bill, kept.source);
  else openForm();
}

onLists(() => {
  company.refresh();
  stockist.refresh();
  lines.forEach((line) => line.product.refresh());
});
onClick("btnIntakeAdd", () => addLine().product.select.focus());
onClick("btnIntakeSave", save);
onClick("btnIntakeReset", async () => {
  if (await mayReplaceForm()) startNew();
});
onActions($("intakeLines"), {
  remove: (_data, button) => {
    const card = button.closest(".item-card");
    lines = lines.filter((line) => line.card !== card);
    card.remove();
    showSum();
    draft.saveSoon();
  },
});
$("intakeCard").addEventListener("input", showSum);

onClick("btnUploadToggle", () => openUpload($("uploadZone").hidden));
onClick("btnUploadClear", clearSelected);
onClick("btnExtract", extract);
for (const id of ["uploadCamera", "uploadGallery"]) {
  $(id).addEventListener("change", (event) => {
    addFiles(event.target.files);
    event.target.value = "";
  });
}
$("uploadText").addEventListener("input", showSelected);
$("uploadText").addEventListener("paste", (event) => {
  if (event.clipboardData.files.length) addFiles(event.clipboardData.files);
});
onActions($("uploadFiles"), {
  drop: ({ index }) => {
    URL.revokeObjectURL(selected[index].address);
    selected.splice(index, 1);
    showSelected();
  },
});
// A file dropped next to the target must not replace the app, and the form with it.
for (const type of ["dragover", "drop"]) document.addEventListener(type, (event) => event.preventDefault());
for (const type of ["dragenter", "dragover"]) $("uploadZone").addEventListener(type, () => $("uploadZone").classList.add("dragover"));
for (const type of ["dragleave", "drop"]) $("uploadZone").addEventListener(type, () => $("uploadZone").classList.remove("dragover"));
$("uploadZone").addEventListener("drop", (event) => addFiles(event.dataTransfer.files));

onActions($("documentList"), { view: openDocument });
