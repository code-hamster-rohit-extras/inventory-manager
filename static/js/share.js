/** Sending a PDF to WhatsApp and other apps. */
import { fetchFile, saveFile } from "./api.js";
import { html } from "./dom.js";
import { day, money, whatsappNumber } from "./format.js";
import { onActions, openDialog } from "./ui.js";

export const whatsappLink = (phone, text) => `https://wa.me/${whatsappNumber(phone)}?text=${encodeURIComponent(text)}`;

/** Opens the phone's share sheet. Where there is none, the user gets the file and a link to the chat. */
export async function shareFile({ path, title, text, phone = "" }) {
  const file = await fetchFile(path);
  const content = { title, text, files: [file] };
  const canShare = Boolean(navigator.canShare?.(content));
  if (canShare && (await openShareSheet(content))) return;

  const dialog = openDialog(title, html`
    <p class="question">${canShare ? "The file is ready." : "Download the file, then attach it in the chat."}</p>
    <div class="form-end">
      ${canShare && html`<button type="button" class="btn btn-primary" data-do="share">Share</button>`}
      <button type="button" class="btn" data-do="download">Download</button>
      <a class="btn btn-whatsapp" href="${whatsappLink(phone, text)}" target="_blank" rel="noopener">Open WhatsApp</a>
    </div>`, { small: true });
  onActions(dialog, {
    share: async () => {
      if (await openShareSheet(content)) dialog.close();
    },
    download: () => saveFile(file),
  });
}

/** False if the browser refused because the tap was too long ago (slow connection): it needs another one. */
async function openShareSheet(content) {
  try {
    await navigator.share(content);
    return true;
  } catch (error) {
    return error.name === "AbortError"; // closed by the user
  }
}

export function shareBill(bill, path = `/api/sales/${bill.bill_id}/pdf`) {
  const text = [
    bill.is_void ? "ESTIMATED BILL - VOID, please ignore it" : "ESTIMATED BILL",
    `Bill no.: ${bill.bill_number}`,
    `Date: ${day(bill.bill_date)}`,
    `From: ${bill.stockist_name}`,
    `To: ${bill.party_name}`,
    `Total: ${money(bill.effective_net)}`,
    `Paid: ${money(bill.amount_paid)}`,
    `Due: ${money(bill.balance_due)}`,
  ].join("\n");
  return shareFile({ path, title: bill.bill_number, text, phone: bill.party_phone });
}
