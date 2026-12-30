"""Figures for the dashboard, and the record of AI usage."""
from __future__ import annotations

import copy
import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from .. import clock
from ..clock import business_date_of, utc_now_iso
from ..domain.billing import balances
from ..domain.values import clean_text, expiry_month_end, round_money, round_qty
from .engine import Change, StoreEngine
from .events import add_ai_usage
from .ids import new_id
from .records import Record
from .rules import lot_balances, same_id
from .state import State

VELOCITY_DAYS = 90
_SALE_MOVEMENTS = {"OUT", "EDIT_OUT", "EDIT_RETURN", "VOID_RETURN", "SALE_RETURN"}
_MONTH = re.compile(r"^20\d{2}-(0[1-9]|1[0-2])$")


class AnalyticsOps(StoreEngine):
    def get_analytics(
        self, stockist_id: int | None = None, low_stock_threshold: float = 10.0, expiring_days: int = 90, months: int = 12,
    ) -> dict[str, Any]:
        with self._lock:
            state, today = self._state, clock.today()
            bills = [bill for bill in state["sale_bills"].values() if _belongs(bill, stockist_id)]
            lots = {int(lot["lot_id"]): lot for lot in state["stock_lots"].values() if _belongs(lot, stockist_id)}
            in_stock = lot_balances(state)
            monthly = _monthly_sales(bills, today)
            due_parties = _due_parties(state, bills, today)
            expiring, expiry_summary = _expiring(state, lots, in_stock, today, max(int(expiring_days), 1))
            low_stock, stock_summary = _stock_levels(state, lots, in_stock, today, max(round_qty(low_stock_threshold), 0.0))
            write_offs, by_reason, write_off_summary = _write_offs(state, lots)

        current_month = today.strftime("%Y-%m")
        current = next((row for row in monthly if row["month"] == current_month), None) or _empty_month(current_month)
        latest = monthly[-1] if monthly else {}
        return {
            "params": {
                "stockist_id": stockist_id, "low_stock": low_stock_threshold, "expiring_days": expiring_days,
                "months": months, "current_month": current_month,
            },
            "summary": {
                "total_bills": sum(row["bills_count"] for row in monthly),
                "pending_bills_count": sum(row["pending_bills_count"] for row in monthly),
                "cumulative_sale": latest.get("cumulative_sale", 0.0),
                "cumulative_paid": latest.get("cumulative_paid", 0.0),
                "cumulative_due": latest.get("cumulative_due", 0.0),
                "refund_due": round_money(sum(balances(bill)["refund_due"] for bill in bills)),
                "current_month_bills": current["bills_count"],
                "current_month_sale": current["sale"],
                "current_month_paid": current["paid"],
                "current_month_due": current["due"],
                "current_month_pending_bills": current["pending_bills_count"],
                **stock_summary, **expiry_summary, **write_off_summary,
            },
            "monthly": monthly[-months:] if months > 0 else monthly,
            "low_stock": low_stock,
            "expiring": expiring,
            "write_off_by_reason": by_reason,
            "write_offs": write_offs[:30],
            "top_due_parties": due_parties[:20],
        }

    # ---------- AI usage ----------

    def get_ai_spend_summary(self) -> dict[str, Any]:
        with self._lock:
            totals = copy.deepcopy(self._state["ai_usage_totals"])
            for entry in self._state["ai_usage_log"]:
                add_ai_usage(totals, entry)
        return {"by_provider": totals, "openai_spent_usd": totals.get("openai", {}).get("total_cost_usd", 0.0)}

    def log_ai_usage(
        self, provider: str, model: str, status: str, input_tokens: int = 0, output_tokens: int = 0,
        estimated_cost_usd: float = 0.0, error_message: str = "",
    ) -> None:
        entry = {
            "usage_id": new_id(),
            "provider": provider,
            "model": model,
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
            "estimated_cost_usd": round(float(estimated_cost_usd), 6),
            "status": status,
            "error_message": clean_text(error_message)[:300],
            "created_at": utc_now_iso(),
        }
        self.commit("ai_usage_logged", lambda _state, _ids: Change({"entry": entry}), settle=False)


def _belongs(record: Record, stockist_id: int | None) -> bool:
    return not stockist_id or same_id(record.get("stockist_id"), stockist_id)


def _empty_month(month: str) -> Record:
    return {"month": month, "bills_count": 0, "pending_bills_count": 0, "sale": 0.0, "paid": 0.0, "due": 0.0}


def _month_of(bill: Record, today: date) -> str:
    """The month of the bill's date, or of its entry if older data has a date that cannot be right."""
    month = (bill.get("bill_date") or "")[:7]
    is_plausible = _MONTH.match(month) and month <= f"{today.year + 1}-12"
    return month if is_plausible else (business_date_of(bill.get("created_at")) or today).strftime("%Y-%m")


def _monthly_sales(bills: list[Record], today: date) -> list[Record]:
    """One row per month, from the first sale until now, with running totals. Voided bills do not count."""
    months: dict[str, Record] = {}
    for bill in bills:
        if bill.get("is_void"):
            continue
        month, money = _month_of(bill, today), balances(bill)
        row = months.setdefault(month, _empty_month(month))
        row["bills_count"] += 1
        row["pending_bills_count"] += money["balance_due"] > 0
        for key, amount in (("sale", money["effective_net"]), ("paid", bill.get("amount_paid")), ("due", money["balance_due"])):
            row[key] = round_money(row[key] + float(amount or 0))
    if months:
        month, last = min(months), max(*months, today.strftime("%Y-%m"))
        while month < last:  # months without sales belong into the chart as well
            year, months_done = divmod(int(month[:4]) * 12 + int(month[5:]), 12)
            month = f"{year}-{months_done + 1:02d}"
            months.setdefault(month, _empty_month(month))
    running = dict.fromkeys(("sale", "paid", "due"), 0.0)
    rows = []
    for _month, row in sorted(months.items()):
        running = {key: round_money(total + row[key]) for key, total in running.items()}
        rows.append({**row, **{f"cumulative_{key}": total for key, total in running.items()}})
    return rows


def _due_parties(state: State, bills: list[Record], today: date) -> list[Record]:
    """Who owes how much, largest amount first."""
    parties: dict[int, Record] = {}
    for bill in bills:
        due = balances(bill)["balance_due"]
        if not due:
            continue
        party = state["parties"].get(str(bill.get("party_id"))) or {}
        row = parties.setdefault(int(bill.get("party_id") or 0), {
            "party_id": bill.get("party_id"), "party_name": party.get("name") or "Unknown", "party_phone": party.get("phone") or "",
            "pending_bills": 0, "due": 0.0, "oldest_bill_date": today.isoformat(),
        })
        row["pending_bills"] += 1
        row["due"] = round_money(row["due"] + due)
        row["oldest_bill_date"] = min(row["oldest_bill_date"], bill.get("bill_date") or today.isoformat())
    for row in parties.values():
        try:
            row["oldest_days"] = max((today - date.fromisoformat(row["oldest_bill_date"][:10])).days, 0)
        except ValueError:
            row["oldest_days"] = 0
    return sorted(parties.values(), key=lambda row: (-row["due"], -row["oldest_days"]))


def _expiring(
    state: State, lots: dict[int, Record], in_stock: dict[int, float], today: date, window: int,
) -> tuple[list[Record], dict[str, float]]:
    """Batches in stock that have expired or will expire within ``window`` days."""
    rows = []
    for lot_id, lot in lots.items():
        available, last_day = in_stock.get(lot_id, 0.0), expiry_month_end(lot.get("expiry_norm"))
        if available <= 0 or last_day is None or (last_day - today).days > window:
            continue
        days_left = (last_day - today).days
        rows.append({
            "lot_id": lot_id,
            "product_id": int(lot["product_id"]),
            "product_name": _product_name(state, lot["product_id"]),
            "stockist_name": (state["stockists"].get(str(lot.get("stockist_id"))) or {}).get("name") or "",
            "batch_no": lot.get("batch_no") or "",
            "expiry_norm": lot["expiry_norm"],
            "days_left": days_left,
            "bucket": "EXPIRED" if days_left < 0 else "30_DAYS" if days_left <= 30 else "SOON",
            "available_qty": available,
            "purchase_rate": round_money(lot.get("purchase_rate")),
            "value_at_risk": round_money(available * float(lot.get("purchase_rate") or 0)),
        })
    rows.sort(key=lambda row: (row["days_left"], -row["value_at_risk"]))
    buckets = [row["bucket"] for row in rows]
    return rows, {
        "expired_count": buckets.count("EXPIRED"),
        "expiring_30_count": buckets.count("30_DAYS"),
        "expiring_soon_count": buckets.count("SOON"),
        "expiry_risk_value": round_money(sum(row["value_at_risk"] for row in rows)),
    }


def _sold_recently(state: State, lots: dict[int, Record], today: date) -> dict[int, float]:
    """product_id -> units sold (less returns) during the last 90 days."""
    since, sold = today - timedelta(days=VELOCITY_DAYS), defaultdict(float)
    for move in state["stock_movements"]:
        lot = lots.get(int(move["lot_id"]))
        if lot and move.get("movement_type") in _SALE_MOVEMENTS and (business_date_of(move.get("created_at")) or date.min) >= since:
            sold[int(lot["product_id"])] -= float(move["qty_delta"])
    return sold


def _stock_levels(
    state: State, lots: dict[int, Record], in_stock: dict[int, float], today: date, threshold: float,
) -> tuple[list[Record], dict[str, float]]:
    """Products that are out of stock or running low. Expired stock does not count as stock."""
    sellable: dict[int, float] = defaultdict(float)
    expired: dict[int, float] = defaultdict(float)
    lot_counts: dict[int, int] = defaultdict(int)
    values = {"sellable": 0.0, "expired": 0.0}
    for lot_id, lot in lots.items():
        product_id, available = int(lot["product_id"]), in_stock.get(lot_id, 0.0)
        last_day = expiry_month_end(lot.get("expiry_norm"))
        is_expired = last_day is not None and last_day < today
        lot_counts[product_id] += 1
        (expired if is_expired else sellable)[product_id] += available
        values["expired" if is_expired else "sellable"] += max(available, 0) * float(lot.get("purchase_rate") or 0)
    sold = _sold_recently(state, lots, today)
    rows = []
    for product_id, lot_count in lot_counts.items():
        available = round_qty(sellable[product_id])
        if available > threshold:
            continue
        pace = max(round_qty(sold.get(product_id, 0.0)), 0.0)
        rows.append({
            "product_id": product_id,
            "product_name": _product_name(state, product_id),
            "available_qty": available,
            "expired_qty": round_qty(expired[product_id]),
            "lots_count": lot_count,
            "sold_90d": pace,
            "days_left": round(available * VELOCITY_DAYS / pace) if available > 0 and pace > 0 else None,
            "status": "LOW" if available > 0 else "OUT",
        })
    rows.sort(key=lambda row: (row["status"] != "OUT", row["available_qty"], -row["sold_90d"]))
    return rows, {
        "out_of_stock_count": sum(row["status"] == "OUT" for row in rows),
        "low_stock_count": sum(row["status"] == "LOW" for row in rows),
        "oversold_count": sum(in_stock.get(lot_id, 0.0) < 0 for lot_id in lots),
        "sellable_stock_value": round_money(values["sellable"]),
        "expired_stock_value": round_money(values["expired"]),
    }


def _write_offs(state: State, lots: dict[int, Record]) -> tuple[list[Record], list[Record], dict[str, float]]:
    rows, reasons = [], {}
    for move in state["stock_movements"]:
        lot = lots.get(int(move["lot_id"]))
        if move.get("movement_type") != "WRITE_OFF" or lot is None:
            continue
        qty, loss = round_qty(abs(float(move["qty_delta"]))), move.get("loss_value")
        loss = round_money(qty * float(lot.get("purchase_rate") or 0) if loss is None else loss)
        code = move.get("reason_code") or "OTHER"
        reason = reasons.setdefault(code, {"reason_code": code, "count": 0, "qty": 0.0, "loss_value": 0.0})
        reason["count"] += 1
        reason["qty"] = round_qty(reason["qty"] + qty)
        reason["loss_value"] = round_money(reason["loss_value"] + loss)
        rows.append({
            "movement_id": move.get("movement_id"),
            "lot_id": int(lot["lot_id"]),
            "product_name": _product_name(state, lot["product_id"]),
            "batch_no": lot.get("batch_no") or "",
            "qty": qty,
            "loss_value": loss,
            "reason_code": code,
            "reason": move.get("reason") or "",
            "created_at": move.get("created_at") or "",
        })
    rows.reverse()  # newest first
    return rows, sorted(reasons.values(), key=lambda reason: -reason["loss_value"]), {
        "write_off_count": len(rows),
        "write_off_qty": round_qty(sum(row["qty"] for row in rows)),
        "write_off_value": round_money(sum(row["loss_value"] for row in rows)),
    }


def _product_name(state: State, product_id: Any) -> str:
    return (state["products"].get(str(product_id)) or {}).get("canonical_name") or "(deleted product)"
