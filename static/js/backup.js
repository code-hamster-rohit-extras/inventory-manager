/** Backups: download all data, and go back to an earlier state. */
import { api, download } from "./api.js";
import { html } from "./dom.js";
import { FormError } from "./fields.js";
import { day, quantity } from "./format.js";
import { ask, onActions, onClick, openDialog, run, toast } from "./ui.js";
import { section } from "./views.js";
import { dataChanged, workspace } from "./workspace.js";

const COPY_NAME = /^state_(\d{4}-\d\d-\d\d)(?:_(\d\d)(\d\d)\d\d)?/;

function copyTitle(name) {
  const [, date, hours, minutes] = COPY_NAME.exec(name) ?? [];
  if (!date) return name;
  return hours ? `${day(date)} ${hours}:${minutes}, made before going back to a backup` : day(date);
}

const megabytes = (bytes) => `${quantity(Math.max(bytes / 1024 / 1024, 0.01).toFixed(2))} MB`;

async function openRestore() {
  const copies = await api("/api/backup/daily");
  const dialog = openDialog("Go back to a backup", html`
    <div class="banner banner-warn">All stock, bills, lists and settings are replaced by those in the backup. What you have now is kept as another
      backup in this list, so you can undo it.</div>
    ${section("Daily copies", copies.length === 0
      ? html`<p class="muted">There are none yet. ${workspace.user.email ? "The app makes one every day that you use it." : "They are made when Google Drive is connected."}</p>`
      : copies.map((copy) => html`
        <div class="cat-item">
          <span>${copyTitle(copy.name)} <span class="muted">${megabytes(copy.size_bytes)}</span></span>
          <button type="button" class="btn btn-sm btn-danger" data-do="useCopy" data-name="${copy.name}">Go back to this</button>
        </div>`))}
    ${section("A backup that you have downloaded", html`
      <label class="btn">Choose the file…<input type="file" class="visually-hidden" accept=".json,application/json"></label>`)}`);

  async function restore(title, send) {
    const done = await ask({
      title: "Replace all data?", text: `Everything is replaced by the backup: ${title}`, confirm: "Replace", danger: true,
      save: async () => {
        const { restored } = await send();
        toast(`Done: ${quantity(restored.products)} products, ${quantity(restored.stock_lots)} batches and ${quantity(restored.sale_bills)} bills.`);
      },
    });
    if (!done) return;
    dialog.close();
    dataChanged();
  }

  onActions(dialog, {
    useCopy: ({ name }) => restore(copyTitle(name), () => (
      api("/api/backup/restore-daily", { method: "POST", body: { name }, label: "Going back to the backup…" })
    )),
  });
  const input = dialog.querySelector("[type=file]");
  input.addEventListener("change", () => run(input, async () => {
    const [file] = input.files;
    input.value = "";
    const body = new FormData();
    body.append("file", await compress(file), "backup.json");
    await restore(file.name, () => api("/api/backup/restore", { method: "POST", body, label: "Going back to the backup…" }));
  }));
}

/** Backups grow large, and the server takes only a few megabytes at once. */
async function compress(file) {
  const isPacked = "CompressionStream" in window;
  const content = isPacked ? await new Response(file.stream().pipeThrough(new CompressionStream("gzip"))).blob() : file;
  if (content.size > workspace.limits.upload_bytes) {
    throw new FormError(`This file is too large: at most ${megabytes(workspace.limits.upload_bytes)} can be sent${isPacked ? "" : ". Try it with a newer browser, which can compress it"}.`);
  }
  return content;
}

onClick("btnBackup", () => download("/api/backup/export", "Preparing the backup…"));
onClick("btnRestore", openRestore);
