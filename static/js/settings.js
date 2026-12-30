/** Settings: the business as it appears on bills, the account, and the AI service. */
import { api } from "./api.js";
import { showCatalog } from "./catalog.js";
import { $, fill, html } from "./dom.js";
import { quantity } from "./format.js";
import { showSync } from "./sync.js";
import { ask, onClick, toast } from "./ui.js";
import { figure, table } from "./views.js";
import { dataChanged, loadStatus, onLists, workspace } from "./workspace.js";

const BUSINESS = {
  business_name: "businessName", business_phone: "businessPhone", business_address: "businessAddress",
  business_gstin: "businessGstin", business_dl_no: "businessLicence", payment_footer: "businessFooter",
};

let filledWith = {};

/** Fills in what is saved, except where something else has been typed. */
function fillBusiness({ overwrite = false } = {}) {
  for (const [name, id] of Object.entries(BUSINESS)) {
    if (overwrite || $(id).value === (filledWith[name] ?? "")) $(id).value = workspace.settings[name] ?? "";
  }
  filledWith = { ...workspace.settings };
}

async function saveBusiness() {
  const typed = Object.entries(BUSINESS).map(([name, id]) => [name, $(id).value.trim()]);
  const changed = Object.fromEntries(typed.filter(([name, value]) => value !== (workspace.settings[name] ?? "")));
  if (Object.keys(changed).length) workspace.settings = await api("/api/settings", { method: "PUT", body: changed });
  fillBusiness({ overwrite: true });
  toast("Saved. New PDFs show these details.");
  dataChanged();
}

function showAccount() {
  const { user } = workspace;
  fill($("accountBox"), html`<div class="grid grid-3">
    ${figure("Name", user.display_name || "-", { compact: true })}
    ${figure("Email", user.email || "-", { compact: true })}
    ${figure("Role", user.role === "OWNER" ? "Owner" : user.role, { compact: true })}</div>`);
  $("btnSignOut").hidden = !user.email;
}

function showAi(ai) {
  const usage = Object.entries(ai.usage_by_provider);
  fill($("aiBox"), html`
    <div class="grid grid-3">
      ${figure("Google Gemini", ai.gemini_configured ? "Ready" : "Not set up", { compact: true, tone: ai.gemini_configured ? "green" : "red", note: ai.gemini_models[0] })}
      ${figure("OpenAI as a reserve", ai.openai_fallback_enabled ? "On" : "Off", { compact: true, note: ai.openai_fallback_enabled && ai.openai_model })}
      ${figure("Spent on OpenAI", `$${ai.openai_spent_usd.toFixed(4)}`, { compact: true, note: `The limit is $${ai.openai_lifetime_cap_usd.toFixed(2)}` })}
    </div>
    ${usage.length > 0 && html`<div class="sec-block">${table([
      ["Service", ([name]) => html`<strong>${name}</strong>`],
      ["Used", ([, row]) => quantity(row.calls), "num"],
      ["Worked", ([, row]) => quantity(row.ok_calls), "num"],
      ["Failed", ([, row]) => quantity(row.error_calls), "num"],
      ["Estimated cost", ([, row]) => `$${row.total_cost_usd.toFixed(4)}`, "num"],
    ], usage)}</div>`}`);
}

export async function show() {
  showAccount();
  showCatalog();
  const status = await loadStatus();
  showSync(status.storage);
  showAi(status.ai);
}

onLists(() => fillBusiness());
onClick("btnBusinessSave", saveBusiness);
onClick("btnSignOut", async () => {
  if (!(await ask({ title: "Sign out?", text: "Forms that you have not saved yet will be lost.", confirm: "Sign out" }))) return;
  await api("/api/auth/logout", { method: "POST", label: "Signing out…" });
  sessionStorage.clear(); // the drafts
  location.assign("/");
});
