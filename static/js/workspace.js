/** The signed-in user, and the lists and settings that several tabs use. */
import { api } from "./api.js";
import { setServerDay } from "./format.js";

export const workspace = {
  user: null,
  companies: [],
  stockists: [],
  parties: [],
  products: [],
  settings: {},
  limits: { upload_bytes: 4_000_000, upload_files: 20 },
};

const listeners = [];

/** Calls `listener` whenever the lists have been loaded again. */
export const onLists = (listener) => listeners.push(listener);

export async function loadLists() {
  const lists = await api("/api/meta");
  Object.assign(workspace, lists, { products: lists.products.map((row) => ({ ...row, name: row.canonical_name })) });
  listeners.forEach((listener) => listener());
}

/** Figures and limits. Also tells which day it is for the server. */
export async function loadStatus() {
  const status = await api("/api/status");
  workspace.limits = status.limits;
  setServerDay(status.today);
  return status;
}

/** Tells the page that something was saved, so that it loads what is visible again. */
export function dataChanged() {
  document.dispatchEvent(new Event("data-changed"));
}

/** Two names are the same if they differ only in upper case and spaces. The server sees it the same way. */
export const nameKey = (text) => String(text ?? "").trim().replace(/\s+/g, " ").toLowerCase();

export const findByName = (rows, name) => rows.find((row) => nameKey(row.name) === nameKey(name));

// ---------- Names to choose from, in groups: [{ label, names }] ----------

export const namesOf = (rows) => [{ label: "", names: rows.map((row) => row.name) }];

/** The company's own products first. */
export function productNames(companyName) {
  const company = findByName(workspace.companies, companyName);
  const isOwn = (product) => company && product.company_id === company.company_id;
  const own = workspace.products.filter(isOwn);
  if (!own.length) return namesOf(workspace.products);
  return [
    { label: company.name, names: own.map((product) => product.name) },
    { label: "Other products", names: workspace.products.filter((product) => !isOwn(product)).map((product) => product.name) },
  ];
}
