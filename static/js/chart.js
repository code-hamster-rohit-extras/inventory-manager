/** Sales per month as columns, divided into what is paid and what is still due. */
import { append, fill, html } from "./dom.js";
import { money, month } from "./format.js";

const HEIGHT = 230;
const TOP = 22;
const BOTTOM = 24;
const LEFT = 50;
const WIDEST_BAR = 24;
const GAP = 2; // between the two parts of a column
const ROUND = 4;
const LABEL_WIDTH = 58;

/** ₹2.5L */
function short(value) {
  const [unit, name] = value >= 1e7 ? [1e7, "Cr"] : value >= 1e5 ? [1e5, "L"] : value >= 1e3 ? [1e3, "K"] : [1, ""];
  return `₹${Number((value / unit).toFixed(2))}${name}`;
}

/** A round distance between the grid lines, so that at most five of them are needed. */
function gridStep(highest) {
  const magnitude = 10 ** Math.floor(Math.log10(highest));
  return [0.2, 0.25, 0.5, 1, 2, 2.5].map((factor) => factor * magnitude).find((step) => highest / step <= 5);
}

/** A bar that stands on `bottom`. Only the end of a column is round. */
function bar(kind, x, width, bottom, height, isEnd) {
  const r = isEnd ? Math.min(ROUND, width / 2, height) : 0;
  const top = bottom - height;
  return html`<path class="${kind}" d="M${x},${bottom}V${top + r}q0,${-r} ${r},${-r}H${x + width - r}q${r},0 ${r},${r}V${bottom}Z"/>`;
}

/** Prepares an element for the chart. The returned function draws the rows of /api/analytics "monthly" into it. */
export function monthChart(container) {
  let months = [];
  let drawnWidth = 0;

  function draw() {
    drawnWidth = container.clientWidth;
    if (!months.length || !drawnWidth) {
      fill(container, "");
      return;
    }
    const highest = Math.max(...months.map((row) => row.sale), 1);
    const step = gridStep(highest);
    const scale = Math.ceil(highest / step) * step;
    const plot = HEIGHT - TOP - BOTTOM;
    const slot = (drawnWidth - LEFT) / months.length;
    const width = Math.min(WIDEST_BAR, slot * 0.7);
    const base = HEIGHT - BOTTOM;
    const y = (value) => base - (value / scale) * plot;
    const lines = Array.from({ length: Math.round(scale / step) + 1 }, (_, index) => index * step);
    const everyLabel = Math.ceil(LABEL_WIDTH / slot);
    const best = months.findIndex((row) => row.sale === highest);

    const column = (row, index) => {
      const centre = LEFT + slot * (index + 0.5);
      const height = (value) => (value > 0 ? Math.max((value / scale) * plot, 1) : 0);
      const paid = height(row.sale - row.due);
      const due = Math.max(height(row.due) - (paid ? GAP : 0), row.due > 0 ? 1 : 0);
      return html`<g>
        ${paid > 0 && bar("paid", centre - width / 2, width, base, paid, !due)}
        ${due > 0 && bar("due", centre - width / 2, width, base - paid - (paid ? GAP : 0), due, true)}
        ${index === best && html`<text class="value" x="${centre}" y="${y(row.sale) - 7}" text-anchor="middle">${short(row.sale)}</text>`}
        ${(months.length - 1 - index) % everyLabel === 0 && html`<text x="${centre}" y="${HEIGHT - 6}" text-anchor="middle">${month(row.month)}</text>`}
        <rect class="hit" data-index="${index}" x="${centre - slot / 2}" y="0" width="${slot}" height="${base}" role="img"
          tabindex="${index === months.length - 1 ? 0 : -1}"
          aria-label="${month(row.month)}: billed ${money(row.sale)}, paid ${money(row.paid)}, due ${money(row.due)}"></rect>
      </g>`;
    };
    fill(container, html`
      <svg viewBox="0 0 ${drawnWidth} ${HEIGHT}" role="group" aria-label="Sales per month">
        ${lines.map((value) => html`
          <line class="gridline" x1="${LEFT}" x2="${drawnWidth}" y1="${y(value)}" y2="${y(value)}"/>
          <text x="${LEFT - 8}" y="${y(value) + 4}" text-anchor="end">${short(value)}</text>`)}
        ${months.map(column)}
      </svg>`);
  }

  // ---------- Details of a month ----------

  function hideDetails() {
    container.querySelector(".chart-tip")?.remove();
  }

  function showDetails(event) {
    const column = event.target.closest("[data-index]");
    if (!column) return;
    hideDetails();
    const row = months[column.dataset.index];
    const tip = append(container, html`
      <div class="chart-tip">
        <strong>${month(row.month)}</strong>
        <div>Billed <strong>${money(row.sale)}</strong></div>
        <div><i class="key-paid"></i>Paid <strong>${money(row.paid)}</strong></div>
        <div><i class="key-due"></i>Due <strong>${money(row.due)}</strong></div>
      </div>`);
    const centre = Number(column.getAttribute("x")) + Number(column.getAttribute("width")) / 2;
    // Beside the column, on the side with more room.
    const left = centre > drawnWidth / 2 ? centre - tip.offsetWidth - WIDEST_BAR : centre + WIDEST_BAR;
    tip.style.left = `${Math.max(0, Math.min(left, drawnWidth - tip.offsetWidth))}px`;
  }

  container.addEventListener("pointerover", showDetails);
  container.addEventListener("pointerleave", hideDetails);
  container.addEventListener("focusin", showDetails);
  container.addEventListener("focusout", hideDetails);
  container.addEventListener("keydown", (event) => { // the arrows go from month to month
    const columns = [...container.querySelectorAll("[data-index]")];
    const next = columns[columns.indexOf(event.target) + { ArrowLeft: -1, ArrowRight: 1 }[event.key]];
    if (!next) return;
    event.preventDefault();
    event.target.setAttribute("tabindex", -1);
    next.setAttribute("tabindex", 0);
    next.focus();
  });
  new ResizeObserver(() => {
    if (container.clientWidth !== drawnWidth) draw();
  }).observe(container);

  return (rows) => {
    months = rows;
    draw();
  };
}
