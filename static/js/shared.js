/** The page for looking at a workspace that somebody else has shared, and for sharing one's own. */
import { api, download, withQuery } from "./api.js";
import { $, fill, html } from "./dom.js";
import { FormError, fillSelect } from "./fields.js";
import { quantity } from "./format.js";
import { uploadAddress } from "./photos.js";
import { startServiceWorker } from "./pwa.js";
import { signIn } from "./signin.js";
import { latestOnly, onActions, onClick, openDialog, showError, toast, whenIdle } from "./ui.js";
import { billBody, billCard, billFigures, billHead, emptyState, originView, stockGroup } from "./views.js";

const PER_PAGE = 40;

/** The workspace that is open: { owner_id, business_name, ... } */
let opened = null;
const address = (path) => `/api/shared/${encodeURIComponent(opened.owner_id)}/${path}`;

/** For every request to the open workspace: when its owner has stopped sharing it, nothing of it stays on the screen. */
async function ofOwner(request) {
  const asked = opened;
  try {
    return await request();
  } catch (error) {
    if (error.code === "not_shared" && asked === opened) {
      for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
      closeWorkspace();
      loadWorkspaces().catch(() => {}); // the refusal itself is shown
    }
    throw error;
  }
}

// ---------- Workspaces shared with me ----------

let workspaces = [];

async function loadWorkspaces() {
  const available = await api("/api/sharing/available");
  workspaces = available.workspaces;
  fill($("sharedList"), workspaces.length === 0
    ? html`<p class="muted">Nobody has shared a workspace with ${available.viewer_email || "you"} yet.</p>`
    : html`<div class="grid grid-3">${workspaces.map((row) => html`
        <button type="button" class="stat-card" data-do="open" data-id="${row.owner_id}">
          <small>Open</small><strong>${row.business_name || row.display_name}</strong><span class="stat-sub">${row.owner_email}</span>
        </button>`)}</div>`);
}

async function openWorkspace({ id }) {
  opened = workspaces.find((row) => row.owner_id === id);
  $("viewer").hidden = false;
  $("viewerTitle").textContent = opened.business_name || opened.display_name;
  $("viewerOwner").textContent = opened.owner_email;
  for (const field of ["viewerStockSearch", "viewerStockist", "viewerBillSearch", "viewerBillStatus"]) $(field).value = "";
  clearLists();
  try {
    const { stockists } = await ofOwner(() => api(address("meta"), { label: "Opening the workspace…" }));
    fillSelect($("viewerStockist"), stockists.map((row) => [row.stockist_id, row.name]), "All stockists");
    showPart("stock");
    $("viewer").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    closeWorkspace();
    throw error;
  }
}

function closeWorkspace() {
  opened = null;
  $("viewer").hidden = true;
  clearLists();
}

function clearLists() {
  for (const list of ["viewerStock", "viewerBills", "viewerBillFigures"]) fill($(list), "");
}

/** "stock" or "bills" */
function showPart(name) {
  for (const button of $("viewerParts").children) button.setAttribute("aria-pressed", button.dataset.part === name);
  $("viewerStockPart").hidden = name !== "stock";
  $("viewerBillPart").hidden = name !== "bills";
  shown = PER_PAGE;
  (name === "stock" ? loadStock : loadBills)().catch(showError);
}

// ---------- Their stock and bills ----------

let shown = PER_PAGE;
const latest = latestOnly();
const moreButton = (left) => left > 0 && html`<div class="show-more"><button type="button" class="btn" data-do="more">Show more (${quantity(left)} left)</button></div>`;

async function loadStock() {
  if (!opened) return; // closed while typing
  await latest(() => ofOwner(() => api(withQuery(address("inventory"), { search: $("viewerStockSearch").value.trim(), stockist_id: $("viewerStockist").value }))), (groups) => {
    if (!opened) return;
    const actions = (lot) => html`<button type="button" class="btn btn-sm" data-do="origin" data-id="${lot.lot_id}">Where it came from</button>`;
    fill($("viewerStock"), groups.length === 0 ? emptyState("Nothing found") : html`
      ${groups.slice(0, shown).map((group) => stockGroup(group, actions, { cost: false }))}
      ${moreButton(groups.length - shown)}`);
  });
}

async function loadBills() {
  if (!opened) return;
  await latest(() => ofOwner(() => api(withQuery(address("sales"), { search: $("viewerBillSearch").value.trim(), status: $("viewerBillStatus").value, limit: shown }))), ({ bills, summary }) => {
    if (!opened) return;
    fill($("viewerBillFigures"), billFigures(summary));
    fill($("viewerBills"), bills.length === 0 ? emptyState("No bills found") : html`
      ${bills.map((bill) => billCard(bill, html`<button type="button" class="btn btn-sm" data-do="bill" data-id="${bill.bill_id}">View</button>`))}
      ${moreButton(summary.count - bills.length)}`);
  });
}

async function openOrigin({ id }) {
  const photos = address("uploads");
  const trace = await ofOwner(() => api(address(`lots/${id}/trace`)));
  openDialog(trace.lot.product_name, originView(trace.origin_document, (item) => uploadAddress(item, photos)));
}

async function openBill({ id }) {
  const pdf = address(`sales/${id}/pdf`);
  const bill = await ofOwner(() => api(address(`sales/${id}`)));
  const dialog = openDialog(bill.bill_number, html`
    ${billHead(bill)}
    <div class="record-actions">
      <a class="btn btn-primary btn-sm" href="${pdf}" target="_blank" rel="noopener">Print</a>
      <button type="button" class="btn btn-sm" data-do="download">Download PDF</button>
    </div>
    ${billBody(bill)}`);
  onActions(dialog, { download: () => ofOwner(() => download(pdf, "Preparing the PDF…")) });
}

// ---------- My own sharing ----------

let emails = [];

function showSharing(settings) {
  emails = settings.allowed_emails;
  $("sharingOn").checked = settings.visible;
  $("sharingName").value = settings.business_name;
  $("sharingState").textContent = settings.visible ? "Shared" : "Private";
  $("sharingState").className = `badge ${settings.visible ? "badge-near_expiry" : "badge-ok"}`;
  showEmails();
}

function showEmails() {
  fill($("sharingEmails"), emails.length === 0 ? html`<span class="muted">Nobody has been added yet.</span>` : emails.map((email) => html`
    <span class="kv-chip">${email} <button type="button" data-do="drop" data-email="${email}" aria-label="Remove ${email}">×</button></span>`));
}

function addEmail() {
  const input = $("sharingEmail");
  const email = input.value.trim().toLowerCase();
  if (!email) return;
  if (!input.validity.valid || !email.includes("@")) throw new FormError("This is not an email address.", input);
  if (!emails.includes(email)) emails.push(email);
  input.value = "";
  showEmails();
}

async function saveSharing() {
  addEmail(); // typed, but not added yet
  const visible = $("sharingOn").checked;
  if (visible && !emails.length) throw new FormError("Enter who may look at your workspace.", $("sharingEmail"));
  showSharing(await api("/api/sharing/mine", { method: "PUT", body: { visible, business_name: $("sharingName").value.trim(), allowed_emails: emails } }));
  toast(visible ? "These people can now look at your stock and bills." : "Your workspace is private.");
}

async function loadSharing() {
  const mine = await api("/api/sharing/mine");
  $("sharingForm").hidden = !mine.can_share || !mine.registry_ok;
  $("sharingProblem").hidden = mine.can_share && mine.registry_ok;
  $("sharingProblem").textContent = mine.can_share ? mine.registry_error : "Sharing works for owners who sign in with Google.";
  showSharing(mine);
}

// ---------- Set-up ----------

onActions($("sharedList"), { open: openWorkspace });
onClick("btnSharedRefresh", loadWorkspaces);
onClick("btnViewerClose", closeWorkspace);
for (const [id, format] of [["btnViewerPdf", "pdf"], ["btnViewerCsv", "csv"]]) {
  onClick(id, () => ofOwner(() => download(address(`snapshot?fmt=${format}`), "Preparing the stock list…")));
}
$("viewerParts").addEventListener("click", ({ target }) => {
  if (target.dataset.part) showPart(target.dataset.part);
});

const filterChanged = (load) => async () => {
  shown = PER_PAGE;
  if (opened) await load();
};
const showMore = (load) => () => {
  shown += PER_PAGE;
  return load();
};
$("viewerStockSearch").addEventListener("input", whenIdle(filterChanged(loadStock)));
$("viewerStockist").addEventListener("change", () => filterChanged(loadStock)().catch(showError));
$("viewerBillSearch").addEventListener("input", whenIdle(filterChanged(loadBills)));
$("viewerBillStatus").addEventListener("change", () => filterChanged(loadBills)().catch(showError));
onActions($("viewerStock"), { origin: openOrigin, more: showMore(loadStock) });
onActions($("viewerBills"), { bill: openBill, more: showMore(loadBills) });

onClick("btnSharingAdd", addEmail);
onClick("btnSharingSave", saveSharing);
onActions($("sharingEmails"), {
  drop: ({ email }) => {
    emails = emails.filter((other) => other !== email);
    showEmails();
  },
});
$("sharingEmail").addEventListener("keydown", (event) => {
  if (event.key === "Enter") $("btnSharingAdd").click();
});

async function start() {
  const user = await signIn();
  if (!user) return;
  $("viewerEmail").textContent = user.email || user.display_name;
  $("app").hidden = false;
  await Promise.all([loadWorkspaces(), loadSharing()]);
}

startServiceWorker();
start().catch(showError);
