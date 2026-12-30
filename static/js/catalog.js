/** The lists behind the forms: companies with their products, stockists, and parties. */
import { api } from "./api.js";
import { $, fill, html } from "./dom.js";
import { plural } from "./format.js";
import { ask, onActions, toast, whenIdle } from "./ui.js";
import { fillList, icon, joined } from "./views.js";
import { dataChanged, onLists, workspace } from "./workspace.js";

const CONTACT = [["phone", "Phone"], ["address", "Address"], ["gstin", "GSTIN"], ["dl_no", "Drug licence no."]];
const KINDS = {
  companies: { one: "company", id: "company_id", fields: CONTACT },
  stockists: { one: "stockist", id: "stockist_id", fields: CONTACT },
  parties: { one: "party", id: "party_id", fields: [["clinic_name", "Clinic / firm / place"], ["phone", "WhatsApp"], ...CONTACT.slice(1)] },
  products: { one: "product", id: "product_id", fields: [["hsn_code", "HSN"], ["pack_size", "Pack"]] },
};
const NO_COMPANY = "0";

const opened = new Set(); // companies whose products are visible

// ---------- Lists ----------

const details = (row) => joined(row.clinic_name, row.pack_size, row.hsn_code && `HSN ${row.hsn_code}`, row.phone, row.address, row.gstin && `GSTIN ${row.gstin}`, row.dl_no && `DL ${row.dl_no}`);

const buttons = (kind, row) => html`
  <button type="button" class="btn btn-sm" data-do="edit" data-kind="${kind}" data-id="${row[KINDS[kind].id]}">Edit</button>
  <button type="button" class="btn btn-sm btn-danger" data-do="remove" data-kind="${kind}" data-id="${row[KINDS[kind].id]}">Delete</button>`;

const rowsOf = (kind) => (rows) => rows.map((row) => html`
  <div class="cat-item">
    <div><strong>${row.name}</strong><div class="small muted">${details(row)}</div></div>
    <span class="toolbar-group">${buttons(kind, row)}</span>
  </div>`);

function searchWords() {
  return $("catalogSearch").value.toLowerCase().split(/\s+/).filter(Boolean);
}

function filter(rows) {
  const words = searchWords();
  return rows.filter((row) => {
    const text = `${row.name} ${row.manufacturer ?? ""} ${details(row)}`.toLowerCase();
    return words.every((word) => text.includes(word));
  });
}

const productsOf = (companyId) => filter(workspace.products.filter((product) => String(product.company_id ?? NO_COMPANY) === companyId));

const companyContent = (company, products) => html`
  <div class="cat-item">
    <span class="muted">${company ? details(company) || "No contact details" : "Edit a product to choose its company."}</span>
    <span class="toolbar-group">
      ${company && [buttons("companies", company), html`<button type="button" class="btn btn-sm btn-soft" data-do="add" data-kind="products" data-company="${company.company_id}">+ Product</button>`]}
    </span>
  </div>
  ${products.length === 0 ? html`<p class="muted">No products yet.</p>` : rowsOf("products")(products)}`;

function companyGroup(company) {
  const id = String(company?.company_id ?? NO_COMPANY);
  const products = productsOf(id);
  const isOpen = opened.has(id) || (searchWords().length > 0 && products.length > 0);
  return html`
    <details class="product-group" data-company="${id}" ${isOpen && "open"}>
      <summary>
        <div class="product-name">${icon("down", "chev")}<h3>${company?.name ?? "Products without a company"}</h3></div>
        <span class="badge">${plural(products.length, "product")}</span>
      </summary>
      <div class="cat-items">${isOpen && companyContent(company, products)}</div>
    </details>`;
}

export function showCatalog() {
  const matching = new Set(filter(workspace.companies));
  const companies = workspace.companies.filter((company) => matching.has(company) || productsOf(String(company.company_id)).length > 0);
  if (productsOf(NO_COMPANY).length > 0) companies.push(null);
  const nothing = (text) => html`<p class="muted">${searchWords().length ? "Nothing found." : text}</p>`;
  fillList("companyList", companies, (rows) => rows.map(companyGroup), { empty: nothing("No companies yet."), first: 30 });
  fillList("stockistList", filter(workspace.stockists), rowsOf("stockists"), { empty: nothing("No stockists yet."), first: 30 });
  fillList("partyList", filter(workspace.parties), rowsOf("parties"), { empty: nothing("No parties yet."), first: 30 });
}

// ---------- Changes ----------

const find = ({ kind, id }) => workspace[kind].find((row) => row[KINDS[kind].id] === Number(id));

function openForm(kind, record, isNew) {
  const { one, id, fields } = KINDS[kind];
  const company = { name: "company_id", label: "Company", value: record.company_id ?? "", options: [["", "No company"], ...workspace.companies.map((row) => [row.company_id, row.name])] };
  return ask({
    title: isNew ? `Add a ${one}` : `Edit ${record.name}`,
    fields: [
      { name: "name", label: "Name", value: record.name, required: true },
      ...(kind === "products" ? [company] : []),
      ...fields.map(([name, label]) => ({ name, label, value: record[name] })),
    ],
    confirm: isNew ? "Add" : "Save",
    cancel: isNew ? "Close" : "Cancel",
    save: async (values, form) => {
      // Only what was changed, so that nobody else's correction of the other details is undone.
      const body = Object.fromEntries(Object.entries(values).filter(([name, value]) => name === "name" || value !== String(record[name] ?? "")));
      if ("company_id" in values && (isNew || "company_id" in body)) body.company_id = Number(values.company_id) || null;
      await api(`/api/catalog/${kind}${isNew ? "" : `/${record[id]}`}`, { method: isNew ? "POST" : "PUT", body });
      toast(isNew ? `${values.name.trim()} is added.` : "Saved.");
      dataChanged();
      if (!isNew) return true;
      form.reset(); // ready for the next one
      form.elements.namedItem("name").focus();
      return false;
    },
  });
}

onActions($("catalog"), {
  add: ({ kind, company }) => openForm(kind, { company_id: Number(company) || null }, true),
  edit: ({ kind, id }) => openForm(kind, find({ kind, id }), false),
  remove: ({ kind, id }) => {
    const record = find({ kind, id });
    return ask({
      title: `Delete ${record.name}?`, text: "This works only while it is not used in stock or bills.", confirm: "Delete", danger: true,
      save: async () => {
        await api(`/api/catalog/${kind}/${id}`, { method: "DELETE" });
        toast(`${record.name} is deleted.`);
        dataChanged();
      },
    });
  },
});

$("companyList").addEventListener("toggle", (event) => {
  const { company: id } = event.target.dataset;
  const content = event.target.querySelector(".cat-items");
  if (!event.target.open) opened.delete(id);
  else if (!content.childElementCount) {
    opened.add(id);
    fill(content, companyContent(workspace.companies.find((row) => String(row.company_id) === id), productsOf(id)));
  }
}, true);
$("catalogSearch").addEventListener("input", whenIdle(async () => showCatalog()));
onLists(() => {
  if (!$("tab-settings").hidden) showCatalog();
});
