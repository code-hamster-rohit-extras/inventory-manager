/** Installing the app, and telling the user when a new version is there. */
import { $ } from "./dom.js";
import { onClick, toast } from "./ui.js";

const VERSION = new URL(import.meta.url).pathname.split("/").at(-3); // /assets/<version>/js/pwa.js

let installPrompt = null;

function showInstall(prompt) {
  installPrompt = prompt;
  const button = $("btnInstall");
  if (button) button.hidden = !prompt;
}

window.addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault();
  showInstall(event);
});
window.addEventListener("appinstalled", () => {
  showInstall(null);
  toast("The app is installed.");
});
if ($("btnInstall")) {
  onClick("btnInstall", async () => {
    await installPrompt.prompt();
    showInstall(null); // a prompt works only once
  });
}

/** The app may stay open for days on a phone, so it asks for a new version each time it is opened again. */
export async function startServiceWorker() {
  if (!("serviceWorker" in navigator)) return; // it needs https, or localhost
  navigator.serviceWorker.addEventListener("message", ({ data }) => {
    if (data.version && data.version !== VERSION) $("updateBar").hidden = false;
  });
  try {
    const registration = await navigator.serviceWorker.register("/sw.js");
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) registration?.update().catch(() => {}); // offline
    });
  } catch (error) {
    console.warn("The app works, but not offline and without automatic updates:", error);
  }
}

onClick("btnUpdate", () => location.reload());
