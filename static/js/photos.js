/** Photos and documents: made smaller before sending, and shown as thumbnails. */
import { html } from "./dom.js";
import { openDialog } from "./ui.js";

const MAX_SIDE = 1600; // the AI service does not get more either
const QUALITY = 0.84;
const PHOTO = /\.(jpe?g|png|webp|gif|bmp|heic|heif)$/i;
const SHOWN_BY_BROWSERS = /\.(jpe?g|png|webp|gif|bmp)$/i;
const DOCUMENT = /\.(pdf|txt|csv|tsv|log)$/i;

export const isAccepted = (file) => PHOTO.test(file.name) || DOCUMENT.test(file.name) || /^(image\/|text\/|application\/pdf)/.test(file.type);

/** Phone cameras make photos of 3 to 12 MB. This one is large enough to read, and quick to send. */
export async function shrink(file) {
  if (!PHOTO.test(file.name) && !file.type.startsWith("image/")) return file;
  const image = new Image();
  image.src = URL.createObjectURL(file);
  try {
    await image.decode();
    const scale = Math.min(1, MAX_SIDE / Math.max(image.naturalWidth, image.naturalHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
    const context = canvas.getContext("2d");
    context.fillStyle = "white"; // transparent parts would become black
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    const content = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", QUALITY));
    if (!content || content.size >= file.size) return file;
    return new File([content], file.name.replace(/\.[^.]*$/, "") + ".jpg", { type: "image/jpeg" });
  } catch {
    return file; // for example HEIC outside of Safari: the server can read it
  } finally {
    URL.revokeObjectURL(image.src);
  }
}

/** Thumbnails of stored files; what a browser cannot show is a link. */
export function attachments(items, addressOf) {
  return items.length > 0 && html`<div class="attachments">${items.map((item) => {
    const name = item.original_filename || (item.stored_rel_path || "").split("/").at(-1) || "File";
    const address = addressOf(item);
    return SHOWN_BY_BROWSERS.test(item.stored_rel_path || item.token || name)
      ? html`<div class="photo"><button type="button" data-zoom="${address}" title="${name}"><img src="${address}" alt="${name}" loading="lazy"></button></div>`
      : html`<a class="file-chip" href="${address}" target="_blank" rel="noopener"><strong>${extension(name)}</strong><span>${name}</span></a>`;
  })}</div>`;
}

export const extension = (name) => (/\.(\w{2,5})$/.exec(name)?.[1] ?? "file").toUpperCase();

export const uploadAddress = (item, folder = "/api/uploads") => `${folder}/${item.stored_rel_path.split("/").map(encodeURIComponent).join("/")}`;

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-zoom]");
  if (button) openDialog("Photo", html`<img class="lightbox-img" src="${button.dataset.zoom}" alt="${button.title}">`);
});
