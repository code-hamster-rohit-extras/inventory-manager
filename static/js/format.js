/** How amounts, quantities and dates are written: ₹12,34,567.50, 31-12-2026, 05/2027. */

const DAY_MS = 86_400_000;
const AMOUNT = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const QUANTITY = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 3 });

const twoDigits = (number) => String(number).padStart(2, "0");

export function money(value) {
  const amount = Number(value) || 0;
  return `${amount < 0 ? "-" : ""}₹${AMOUNT.format(Math.abs(amount))}`;
}

export const quantity = (value) => QUANTITY.format(Number(value) || 0);

export const plural = (count, one, many = `${one}s`) => `${quantity(count)} ${Number(count) === 1 ? one : many}`;

/** 31-12-2026 from an ISO date; anything else as it is. */
export function day(iso) {
  const parts = /^(\d{4})-(\d\d)-(\d\d)/.exec(iso || "");
  return parts ? `${parts[3]}-${parts[2]}-${parts[1]}` : iso || "-";
}

/** Date and time on this device's clock, from a stored time (which is in UTC). */
export function moment(iso) {
  const date = new Date(/(Z|[+-]\d\d:?\d\d)$/.test(iso || "") ? iso : `${iso}Z`);
  if (Number.isNaN(date.getTime())) return iso || "-";
  return `${day(localDay(date))} ${twoDigits(date.getHours())}:${twoDigits(date.getMinutes())}`;
}

/** 05/2027, the way it is printed on a pack. */
export function expiry(canonical, printed = "") {
  const parts = /^(\d{4})-(\d\d)$/.exec(canonical || "");
  return parts ? `${parts[2]}/${parts[1]}` : canonical || printed || "-";
}

/** Dec 2026 */
export function month(text) {
  const [year, number] = text.split("-").map(Number);
  return new Date(year, number - 1, 1).toLocaleDateString("en-GB", { month: "short", year: "numeric" });
}

// ---------- Today ----------

let clockError = 0; // in days: some phones have the wrong date, and bills would get it too

export function localDay(date) {
  return `${date.getFullYear()}-${twoDigits(date.getMonth() + 1)}-${twoDigits(date.getDate())}`;
}

export function setServerDay(iso) {
  clockError = Math.round((Date.parse(iso) - Date.parse(localDay(new Date()))) / DAY_MS) || 0;
}

export function now() {
  const date = new Date();
  date.setDate(date.getDate() + clockError);
  return date;
}

export const today = () => localDay(now());

// ---------- Telephone ----------

/** The number as wa.me needs it: digits only, with the country code. Empty if it is not a mobile number. */
export function whatsappNumber(phone) {
  const [first] = String(phone ?? "").split(/[/,;]|\bor\b/i);
  const digits = first.replace(/\D/g, "").replace(/^0+/, "");
  if (digits.length === 10) return `91${digits}`;
  return digits.length > 10 && digits.length <= 15 ? digits : "";
}
