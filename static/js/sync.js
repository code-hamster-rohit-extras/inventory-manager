/** What the user sees of the sync with Google Drive, and news from other devices. */
import { api, expectEvent, shownEvents } from "./api.js";
import { $, fill, html } from "./dom.js";
import { moment, plural } from "./format.js";
import { onClick, toast } from "./ui.js";
import { figure } from "./views.js";

const CHECK_MS = 30_000;
const LABELS = { synced: "Synced", syncing: "Syncing…", pending: "Waiting", error: "Not synced", local_only: "Local" };

/** Shows the state in the header and in the settings. */
export function showSync(status) {
  const waiting = status.pending_events + status.pending_files;
  const label = LABELS[status.status];
  $("syncPill").className = `sync-pill ${status.status}`;
  $("syncPill").textContent = waiting && status.status !== "local_only" ? `${label} (${waiting})` : label;
  fill($("syncBox"), html`
    ${status.last_error && html`<div class="banner banner-err">${status.last_error}${
      waiting > 0 && ` ${plural(waiting, "change")} will be sent as soon as it works again.`}</div>`}
    ${status.unusable_events > 0 && html`<div class="banner banner-warn">
      ${plural(status.unusable_events, "file")} with changes in Google Drive cannot be read, so these changes are missing here.</div>`}
    ${status.dropped_events.length > 0 && html`<div class="banner banner-warn">
      These changes were left out, because somebody else had changed the same thing first. Check them, and enter them again if necessary:
      <ul>${status.dropped_events.map((event) => html`<li>${event.type.replaceAll("_", " ")}, ${moment(event.timestamp)}</li>`)}</ul></div>`}
    <div class="grid grid-3">
      ${figure("Your data", status.gdrive_connected ? "In Google Drive" : "On this computer", { compact: true })}
      ${figure("Not sent yet", waiting ? plural(waiting, "change") : "Nothing", { compact: true, tone: waiting > 0 && "amber" })}
      ${figure("Last sync", status.last_sync_at ? moment(status.last_sync_at) : "-", { compact: true })}
    </div>`);
}

async function syncNow() {
  const { sync } = await api("/api/sync/now", { method: "POST" });
  showSync(sync);
  if (sync.status === "local_only") toast("Your data is stored on this computer.");
  else if (sync.status === "synced") toast("Everything is in Google Drive.");
  else toast(sync.last_error || "Not everything has been sent yet.", true);
}

/** Looks for changes from other devices while the page is visible. `reload` loads again what is shown. */
export function watchSync(reload) {
  async function check() {
    if (document.hidden) return;
    try {
      const status = await api("/api/sync/status", { quiet: true });
      showSync(status);
      if (shownEvents.has(status.last_event_id)) return;
      expectEvent(status.last_event_id);
      await reload();
      shownEvents.add(status.last_event_id);
    } catch {
      // Nobody asked for this, so nobody is bothered. The next check comes soon.
    }
  }
  setInterval(check, CHECK_MS);
  document.addEventListener("visibilitychange", check);
}

onClick("syncPill", syncNow);
onClick("btnSync", syncNow);
