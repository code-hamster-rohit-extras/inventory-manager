"""Stock on hand: listing, tracing a batch, corrections and write-offs."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

from ..clock import utc_now_iso
from ..domain.values import (
    clean_name,
    clean_text,
    expiry_status,
    money_text,
    normalize_batch,
    normalize_text,
    parse_money,
    parse_percent,
    parse_qty,
    qty_text,
    require_expiry,
    round_money,
    round_qty,
    rupees,
)
from ..errors import Conflict, InvalidInput, NotFound
from .catalog import maker_name
from .engine import Change, StoreEngine
from .records import NamedRecords, Record
from .rules import lot_balance, lot_balances, movement, same_id, write_off_movement
from .state import State, current_id, find

WRITE_OFF_REASONS = ("EXPIRED", "DAMAGED", "RETURNED_TO_SUPPLIER", "THEFT_LOSS", "WRONG_ENTRY", "SAMPLE", "OTHER")
_NO_EXPIRY = "9999-99"  # sorts after every real expiry

_PRICES: tuple[tuple[str, str, Callable[..., float]], ...] = (
    ("purchase_rate", "Buy Rate", parse_money), ("mrp", "MRP", parse_money), ("sale_rate", "PTR", parse_money),
    ("discount_pct", "Disc %", parse_percent), ("gst_pct", "GST %", parse_percent),
)
_TEXTS = (("hsn_code", "HSN"), ("pack_size", "Pack"), ("rack_location", "Rack"), ("mfg_date", "Mfg Date"))


def _lot(state: State, lot_id: int) -> Record:
    lot = find(state, "stock_lots", lot_id)
    if lot is None:
        raise NotFound("This stock batch does not exist.")
    return lot


def _related(state: State, lot: Record) -> tuple[Record, Record, Record, Record]:
    """(product, stockist, company, source document) of a lot; empty where something is missing."""
    return (
        state["products"].get(str(lot["product_id"])) or {},
        state["stockists"].get(str(lot["stockist_id"])) or {},
        state["companies"].get(str(lot.get("company_id"))) or {},
        state["source_documents"].get(str(lot.get("source_doc_id"))) or {},
    )


def _lot_details(state: State, lot: Record, available: float) -> Record:
    """What both the stock list and the batch history show about a lot."""
    return {
        "lot_id": int(lot["lot_id"]),
        "product_id": int(lot["product_id"]),
        **{key: lot.get(key) or "" for key in ("batch_no", "expiry_raw", "expiry_norm", "pack_size", "hsn_code", "rack_location", "mfg_date")},
        "expiry_status": expiry_status(lot.get("expiry_norm")),
        **{key: round_money(lot.get(key)) for key, _label, _parse in _PRICES},
        "initial_qty": round_qty(lot.get("initial_qty")),
        "free_qty": round_qty(lot.get("free_qty")),
        "available_qty": available,
        "is_disposed": bool(lot.get("is_disposed")) and available <= 0,
        "disposal_reason_code": lot.get("disposal_reason_code") or "",
        "extra_fields": dict(lot.get("extra_fields") or {}),
        "created_at": lot.get("created_at") or "",
    }


class StockOps(StoreEngine):
    # ---------- Reading ----------

    def get_active_product_count(self) -> int:
        with self._lock:
            in_stock = lot_balances(self._state)
            return len({
                int(lot["product_id"]) for lot in self._state["stock_lots"].values() if in_stock.get(int(lot["lot_id"]), 0) > 0
            })

    def list_grouped_inventory(
        self, stockist_id: int | None = None, search: str = "", include_zero: bool = False, exclude_expired: bool = False,
    ) -> list[dict[str, Any]]:
        """Products with their lots, earliest expiry first.

        ``exclude_expired`` leaves only what can be sold. Oversold lots (negative stock) are always part
        of the full list, because somebody has to look into them.
        """
        words = normalize_text(search).split()
        with self._lock:
            state = self._state
            in_stock = lot_balances(state)
            photos = Counter(int(row["doc_id"]) for row in state["source_document_images"].values())
            products: dict[int, dict[str, Any]] = {}
            for lot in state["stock_lots"].values():
                available = in_stock.get(int(lot["lot_id"]), 0.0)
                if (stockist_id and not same_id(lot["stockist_id"], stockist_id)) or (available == 0 and not include_zero):
                    continue
                product, stockist, company, doc = _related(state, lot)
                expired = expiry_status(lot.get("expiry_norm")) == "EXPIRED"
                if exclude_expired and (expired or available <= 0):
                    continue
                company_name = company.get("name") or doc.get("company_name_raw") or ""
                maker = maker_name(state, product)
                if words:
                    texts = (
                        product.get("canonical_name"), *(product.get("aliases") or []), maker, lot.get("batch_no"),
                        doc.get("bill_no"), company_name, stockist.get("name"),
                    )
                    haystack = " ".join(text for text in texts if text).lower()
                    if not all(word in haystack for word in words):
                        continue
                value = round_money(max(available, 0) * float(lot.get("purchase_rate") or 0))
                group = products.setdefault(int(lot["product_id"]), {
                    "product_id": int(lot["product_id"]),
                    "canonical_name": product.get("canonical_name") or "(deleted product)",
                    "manufacturer": maker,
                    "hsn_code": lot.get("hsn_code") or product.get("hsn_code") or "",
                    "pack_size": lot.get("pack_size") or product.get("pack_size") or "",
                    "category": product.get("category") or "",
                    **dict.fromkeys(("total_available_qty", "sellable_qty", "expired_qty"), 0.0),
                    **dict.fromkeys(("total_stock_value", "sellable_stock_value", "expired_stock_value"), 0.0),
                    "lots": [],
                })
                part = "expired" if expired else "sellable"
                for key in ("total_available_qty", f"{part}_qty"):
                    group[key] = round_qty(group[key] + available)
                for key in ("total_stock_value", f"{part}_stock_value"):
                    group[key] = round_money(group[key] + value)
                group["lots"].append({
                    **_lot_details(state, lot, available),
                    "stockist_id": int(lot["stockist_id"]),
                    "stockist_name": stockist.get("name") or "",
                    "company_name": company_name,
                    "source_doc_id": int(lot.get("source_doc_id") or 0),
                    "source_bill_no": doc.get("bill_no") or "",
                    "source_bill_date": doc.get("bill_date") or "",
                    "source_entry_mode": doc.get("entry_mode") or "MANUAL",
                    "source_document_type": doc.get("document_type") or "",
                    "image_count": photos[int(lot.get("source_doc_id") or 0)],
                    "stock_value": value,
                })
        for group in products.values():
            group["variant_count"] = len(group["lots"])
            group["lots"].sort(key=lambda lot: (lot["expiry_norm"] or _NO_EXPIRY, lot["purchase_rate"], lot["lot_id"]))
        return sorted(products.values(), key=lambda group: (group["canonical_name"].lower(), group["product_id"]))

    def get_lot_trace(self, lot_id: int) -> dict[str, Any]:
        """Where a batch came from and where it went."""
        with self._lock:
            state = self._state
            lot = _lot(state, lot_id)
            lot_id = lot["lot_id"]
            product, stockist, company, doc = _related(state, lot)

            def bill_of(row: Record, field: str) -> tuple[Record, str]:
                bill = state["sale_bills"].get(str(row.get(field))) or {}
                return bill, (state["parties"].get(str(bill.get("party_id"))) or {}).get("name") or ""

            moves = []
            for move in state["stock_movements"]:
                if same_id(move["lot_id"], lot_id):
                    bill, party = bill_of(move, "sale_bill_id")
                    moves.append({**move, "sale_bill_number": bill.get("bill_number"), "party_name": party})
            sales = []
            for item in state["sale_bill_items"].values():
                if same_id(item["lot_id"], lot_id):
                    bill, party = bill_of(item, "bill_id")
                    sales.append({
                        **{key: bill.get(key) for key in ("bill_id", "bill_number", "bill_date", "payment_status")},
                        "is_void": bill.get("is_void") or 0,
                        "party_name": party,
                        "ptr": item.get("ptr", item.get("rate", 0)),
                        **{key: item.get(key) or 0 for key in ("qty", "bonus_pct", "mrp_snapshot", "line_total")},
                    })
            images = (row for row in state["source_document_images"].values() if same_id(row["doc_id"], lot.get("source_doc_id")))
            return {
                "lot": {
                    **_lot_details(state, lot, lot_balance(state, lot_id)),
                    "product_name": product.get("canonical_name") or "",
                    "manufacturer": maker_name(state, product),
                    "stockist_name": stockist.get("name") or "",
                    "modification_log": list(lot.get("modification_log") or []),
                },
                "origin_document": {
                    "doc_id": int(lot.get("source_doc_id") or 0),
                    "company_name": company.get("name") or doc.get("company_name_raw") or "",
                    "stockist_name": stockist.get("name") or "",
                    **{key: doc.get(key) or "" for key in ("bill_no", "bill_date", "document_type", "ai_provider", "ai_model", "notes", "created_at")},
                    "entry_mode": doc.get("entry_mode") or "MANUAL",
                    "grand_total": round_money(doc.get("grand_total")),
                    "extra_fields": dict(doc.get("extra_fields") or {}),
                    "images": sorted((dict(row) for row in images), key=lambda row: int(row["image_id"])),
                },
                "forward_sales": sorted(sales, key=lambda sale: int(sale["bill_id"] or 0), reverse=True),
                "movements": moves,
            }

    # ---------- Corrections ----------

    def adjust_lot_stock(self, lot_id: int, qty_delta: Any, reason: str, request_id: str = "") -> dict[str, Any]:
        delta, note = parse_qty(qty_delta, "Adjustment", minimum=-10_000_000), clean_text(reason)
        if delta == 0:
            raise InvalidInput("Enter by how much the stock should change.")
        if not note:
            raise InvalidInput("Enter a reason for the adjustment.")

        def build(state: State, ids: Any) -> Change:
            target = int(_lot(state, lot_id)["lot_id"])
            available = lot_balance(state, target)
            if round_qty(available + delta) < 0:
                raise InvalidInput(f"Only {qty_text(available)} in stock, so it cannot be reduced by {qty_text(-delta)}.")
            return Change({"movement": movement(ids, target, "ADJUST", delta, note, utc_now_iso())}, target)

        self.commit("stock_adjusted", build, request_id=request_id)
        return {"lot_id": int(lot_id), "available_qty": self.available(lot_id), "qty_delta": delta}

    def modify_lot(self, lot_id: int, payload: dict[str, Any], actor: str = "Owner", request_id: str = "") -> dict[str, Any]:
        """Correct a batch. Only fields that really differ are changed, so two people can edit at once.

        ``expected_available_qty`` is the quantity shown when the form was opened. If stock has moved since
        then, an edited quantity is refused instead of silently undoing a sale.
        """
        changes: list[str] = []

        def build(state: State, ids: Any) -> Change | None:
            changes.clear()
            lot, now, note = _lot(state, lot_id), utc_now_iso(), clean_text(payload.get("reason"))
            names = NamedRecords(state)
            patch = _changed_fields(state, lot, payload, names, changes)
            move = _quantity_edit(state, lot, payload, note, now, ids, changes)
            if not changes:
                return None
            entry = {"edited_at": now, "edited_by": actor, "reason": note, "changes": list(changes)}
            return _lot_change(lot, patch, entry, move, names)

        self.commit("lot_modified", build, request_id=request_id)
        return {"lot_id": int(lot_id), "available_qty": self.available(lot_id), "changes": changes}

    def write_off_lot(
        self, lot_id: int, qty: Any, reason_code: str, reason: str, actor: str = "Owner", request_id: str = "",
    ) -> dict[str, Any]:
        """Take expired, damaged or lost goods out of stock. Without ``qty``, everything that is left."""
        code, note = clean_text(reason_code).upper(), clean_text(reason)
        if code not in WRITE_OFF_REASONS:
            raise InvalidInput(f"Choose a reason: {', '.join(WRITE_OFF_REASONS)}.")
        if not note:
            raise InvalidInput("Enter a note that explains the write-off.")
        removed: dict[str, float] = {}

        def build(state: State, ids: Any) -> Change:
            lot, now = _lot(state, lot_id), utc_now_iso()
            available = lot_balance(state, lot["lot_id"])
            if available <= 0:
                raise InvalidInput("There is nothing left of this batch.")
            amount = available if qty is None else parse_qty(qty)
            if amount <= 0:
                raise InvalidInput("Enter a quantity greater than zero.")
            if amount > available:
                raise InvalidInput(f"Only {qty_text(available)} in stock, so {qty_text(amount)} cannot be written off.")
            left = round_qty(available - amount)
            move = write_off_movement(ids, lot, amount, code, note, now, recorded_by=actor)
            removed.update(qty=amount, loss=move["loss_value"])
            text = f"Write-off ({code}): {qty_text(amount)} removed (Qty {qty_text(available)} -> {qty_text(left)}, loss {rupees(move['loss_value'])})"
            entry = {"edited_at": now, "edited_by": actor, "reason": move["reason"], "changes": [text]}
            patch = {} if left > 0 else {"is_disposed": True, "disposal_reason_code": code, "disposed_at": now}
            return _lot_change(lot, patch, entry, move)

        self.commit("lot_modified", build, request_id=request_id)
        left = self.available(lot_id)
        return {
            "lot_id": int(lot_id), "removed_qty": removed.get("qty", 0.0), "available_qty": left,
            "reason_code": code, "loss_value": removed.get("loss", 0.0), "is_disposed": left <= 0,
        }

    def available(self, lot_id: int) -> float:
        with self._lock:
            return lot_balance(self._state, current_id(self._state, "lot_id", lot_id))


def _lot_change(lot: Record, patch: Record, entry: Record, move: Record | None, names: NamedRecords | None = None) -> Change:
    log = [*(lot.get("modification_log") or []), entry]
    return Change({
        **(names.payload() if names else {}),
        "lot": {**lot, **patch, "modification_log": log},
        "patch": patch,
        "log_entry": entry,
        "movement": move,
    }, int(lot["lot_id"]))


def _changed_fields(state: State, lot: Record, payload: dict[str, Any], names: NamedRecords, changes: list[str]) -> Record:
    """Compare the form with the lot. Fields that are missing (None) are not part of the edit."""
    given = {key: value for key, value in payload.items() if value is not None}
    product, stockist, company, _doc = _related(state, lot)
    patch: Record = {}

    def change(field: str, label: str, old: Any, new: Any, value: Any = None) -> None:
        changes.append(f"{label}: {old or '-'} -> {new or '-'}")
        patch[field] = new if value is None else value

    if "product_name" in given and normalize_text(given["product_name"]) != normalize_text(product.get("canonical_name")):
        found = names.product(
            given["product_name"], manufacturer=given.get("company_name") or company.get("name"),
            hsn_code=given.get("hsn_code") or lot.get("hsn_code"), pack_size=given.get("pack_size") or lot.get("pack_size"),
        )
        change("product_id", "Product", product.get("canonical_name"), found["canonical_name"], found["product_id"])
    if "stockist_name" in given and normalize_text(given["stockist_name"]) != normalize_text(stockist.get("name")):
        found = names.contact("stockists", given["stockist_name"])
        change("stockist_id", "Stockist", stockist.get("name"), found["name"], found["stockist_id"])
    if "company_name" in given and normalize_text(given["company_name"]) != normalize_text(company.get("name")):
        new_name = clean_name(given["company_name"])
        found = names.contact("companies", new_name) if new_name else {}
        changes.append(f"Company: {company.get('name') or '-'} -> {new_name or '-'}")
        patch["company_id"] = found.get("company_id")
    if "batch_no" in given and (batch := normalize_batch(given["batch_no"])) != (lot.get("batch_no") or ""):
        change("batch_no", "Batch", lot.get("batch_no"), batch)
    if "expiry_date" in given:
        printed = clean_text(given["expiry_date"])[:40]
        if printed not in (lot.get("expiry_raw") or "", lot.get("expiry_norm") or ""):
            expiry = require_expiry(printed)
            if expiry != (lot.get("expiry_norm") or ""):
                change("expiry_norm", "Expiry", lot.get("expiry_norm"), expiry)
                patch["expiry_raw"] = printed
    for field, label, parse in _PRICES:
        if field in given:
            old, new = round_money(lot.get(field)), parse(given[field], label)
            if new != old:
                changes.append(f"{label}: {money_text(old)} -> {money_text(new)}")
                patch[field] = new
    for field, label in _TEXTS:
        if field in given and (text := clean_text(given[field])) != (lot.get(field) or ""):
            change(field, label, lot.get(field), text)
    mrp, ptr = (round_money(patch.get(field, lot.get(field))) for field in ("mrp", "sale_rate"))
    if {"mrp", "sale_rate"} & patch.keys() and 0 < mrp < ptr:
        raise InvalidInput(f"PTR ({rupees(ptr)}) cannot be higher than MRP ({rupees(mrp)}).")
    return patch


def _quantity_edit(
    state: State, lot: Record, payload: dict[str, Any], note: str, now: str, ids: Any, changes: list[str],
) -> Record | None:
    if payload.get("available_qty") is None:
        return None
    available, wanted = lot_balance(state, lot["lot_id"]), parse_qty(payload["available_qty"], "Quantity in stock")
    seen = payload.get("expected_available_qty")
    if (seen is not None and round_qty(seen) == wanted) or wanted == available:
        return None  # the user did not touch the quantity
    if seen is not None and round_qty(seen) != available:
        raise Conflict(
            f"Stock of this batch changed from {qty_text(seen)} to {qty_text(available)} while you were editing. "
            "Check the quantity and save again.",
            code="stock_changed", available_qty=available,
        )
    changes.append(f"Qty: {qty_text(available)} -> {qty_text(wanted)}")
    text = note or f"Edited qty ({qty_text(available)} -> {qty_text(wanted)})"
    return movement(ids, lot["lot_id"], "EDIT", round_qty(wanted - available), text, now)
