/**
 * Bill arithmetic for the preview while typing. It follows app/domain/billing.py step by step, in whole
 * paise, so that the total on the screen is the total that will be saved.
 */

const MAX = 1e12; // far above anything the server accepts

/** A positive number as an integer with `places` decimals, rounded half up: 12.345 -> 1235n */
function scaled(value, places) {
  const number = Math.min(Math.max(Number(value) || 0, 0), MAX);
  const [whole, fraction = ""] = (number < 1e-6 ? "0" : String(number)).split(".");
  const kept = BigInt(whole + fraction.slice(0, places).padEnd(places, "0"));
  return fraction[places] >= "5" ? kept + 1n : kept;
}

const divide = (value, divisor) => (value + divisor / 2n) / divisor; // rounded half up

const percent = (value) => (Number(value) > 100 ? 10_000n : scaled(value, 2));

/** Qty x PTR, less bonus %, less discount %, plus GST %: all amounts in paise. */
export function lineAmounts({ qty, ptr, bonus_pct = 0, discount_pct = 0, gst_pct = 0 }) {
  const gross = divide(scaled(qty, 3) * scaled(ptr, 2), 1000n);
  const bonus = divide(gross * percent(bonus_pct), 10_000n);
  const discount = divide((gross - bonus) * percent(discount_pct), 10_000n);
  const taxable = gross - bonus - discount;
  const tax = divide(taxable * percent(gst_pct), 10_000n);
  return { gross, bonus, discount, tax, total: taxable + tax };
}

export function billTotals(lines) {
  const totals = { gross: 0n, bonus: 0n, discount: 0n, tax: 0n, total: 0n };
  for (const line of lines.map(lineAmounts)) {
    for (const key of Object.keys(totals)) totals[key] += line[key];
  }
  return totals;
}

export const toRupees = (paise) => Number(paise) / 100;
