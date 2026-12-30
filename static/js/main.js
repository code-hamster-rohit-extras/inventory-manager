/** The app: start-up, tabs, and loading again what has changed. */
import * as analytics from "./analytics.js";
import "./backup.js";
import { $ } from "./dom.js";
import * as intake from "./intake.js";
import * as newBill from "./new-bill.js";
import { startServiceWorker } from "./pwa.js";
import * as register from "./register.js";
import * as settings from "./settings.js";
import { signIn } from "./signin.js";
import * as stock from "./stock.js";
import { showSync, watchSync } from "./sync.js";
import { onClick, showError } from "./ui.js";
import { loadLists, loadStatus, workspace } from "./workspace.js";

const TABS = { intake, stock, newbill: newBill, register, settings, analytics };

let openedTab = "";

// ---------- Tabs ----------

const tabInAddress = () => {
  const name = new URLSearchParams(location.search).get("tab");
  return Object.hasOwn(TABS, name) ? name : "intake";
};

/** `preset` is passed on to the tab, for example the filters that a figure stands for. */
async function openTab(name, preset) {
  for (const tab of Object.keys(TABS)) $(`tab-${tab}`).hidden = tab !== name;
  for (const button of document.querySelectorAll("header [data-tab], nav [data-tab]")) {
    if (button.dataset.tab === name) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  if (name !== openedTab) window.scrollTo(0, 0);
  openedTab = name;
  await TABS[name].show(preset);
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-tab]");
  if (!button) return;
  const { tab, ...preset } = button.dataset;
  if (tab !== openedTab) history.pushState(null, "", tab === "intake" ? "/" : `/?tab=${tab}`);
  openTab(tab, preset).catch(showError);
});
window.addEventListener("popstate", () => openTab(tabInAddress()).catch(showError));

// ---------- Data ----------

const reload = () => Promise.all([loadLists(), TABS[openedTab].show()]);

document.addEventListener("data-changed", () => reload().catch(showError));

// ---------- Start ----------

async function start() {
  $("startProblem").hidden = true;
  try {
    workspace.user = await signIn();
    if (!workspace.user) return;
    const [status] = await Promise.all([loadStatus(), loadLists()]);
    showSync(status.storage);
  } catch (error) {
    if (!error.expected) console.error(error);
    $("startProblemText").textContent = error.expected ? error.message : "Something went wrong on this page.";
    $("startProblem").hidden = error.status === 401; // then the sign-in screen is there
    return;
  }
  intake.start();
  newBill.start();
  $("app").hidden = false;
  watchSync(reload);
  await openTab(tabInAddress()).catch(showError);
}

onClick("btnStartAgain", start);
startServiceWorker();
start();
