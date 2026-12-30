"""Stock intake: a supplier's bill becomes a document, its lines, stock lots and movements."""
from __future__ import annotations

import json
import uuid
from collections import Counter
from typing import Any

from ..clock import utc_now_iso
from ..domain.billing import line_amounts
from ..domain.values import (
    clean_name,
    clean_text,
    normalize_batch,
    normalize_text,
    parse_money,
    parse_percent,
    parse_qty,
    require_date,
    require_expiry,
    round_money,
    round_qty,
    rupees,
    slugify,
)
from ..errors import Conflict, InvalidInput, NotFound
from .attachments import AttachmentOps, original_name
from .engine import Change
from .ids import new_id
from .records import NamedRecords, Record
from .rules import movement, same_id
from .state import TABLES, State, find

_LINE_NUMBERS = ("mrp", "purchase_rate", "sale_rate", "discount_pct", "gst_pct")


def _extra_fields(value: Any) -> dict[str, str]:
    """Additional printed details, limited to a sensible size."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = {"note": value}
    if not isinstance(value, dict):
        return {}
    return {clean_name(key)[:80]: clean_text(text)[:500] for key, text in list(value.items())[:40] if clean_name(key)}


def _read_line(item: Record, number: int, company_name: str) -> Record:
    """Check one line of the form. Error messages name the product, because bills can have fifty lines."""
    name = clean_name(item.get("product_name"))
    if not name:
        raise InvalidInput(f"Line {number} has no product name.")
    of = f"of '{name}'"
    qty, free_qty = parse_qty(item.get("qty"), f"Quantity {of}"), parse_qty(item.get("free_qty"), f"Free quantity {of}")
    if qty + free_qty <= 0:
        raise InvalidInput(f"Enter a quantity for '{name}'.")
    rate, mrp = parse_money(item.get("purchase_rate"), f"Purchase rate {of}"), parse_money(item.get("mrp"), f"MRP {of}")
    ptr = parse_money(item.get("sale_rate"), f"PTR {of}") or mrp or rate
    if 0 < mrp < ptr:
        raise InvalidInput(f"PTR {of} ({rupees(ptr)}) is higher than its MRP ({rupees(mrp)}). Check both prices.")
    discount, gst = parse_percent(item.get("discount_pct"), f"Discount % {of}"), parse_percent(item.get("gst_pct"), f"GST % {of}")
    printed_expiry = clean_text(item.get("expiry_date") or item.get("expiry_raw"))[:40]
    return {
        "product_name_raw": name,
        "manufacturer_raw": clean_name(item.get("manufacturer")) or company_name,
        "hsn_code": clean_text(item.get("hsn_code")),
        "pack_size": clean_text(item.get("pack_size")),
        "batch_no": normalize_batch(item.get("batch_no")),
        "expiry_raw": printed_expiry,
        "expiry_norm": require_expiry(printed_expiry, f"Expiry {of}"),
        "qty": qty,
        "free_qty": free_qty,
        "mrp": mrp,
        "purchase_rate": rate,
        "sale_rate": ptr,
        "discount_pct": discount,
        "gst_pct": gst,
        "line_total": parse_money(item.get("line_total"), f"Total {of}") or line_amounts(qty, rate, 0, discount, gst)["line_total"],
        "extra_fields": _extra_fields(item.get("extra_fields")),
    }


class IntakeOps(AttachmentOps):
    def commit_intake(self, payload: dict[str, Any], staging_tokens: list[str] | None = None, request_id: str = "") -> dict[str, Any]:
        """Save a checked bill: adds stock, and files its photos."""
        wanted = self._checked_tokens(staging_tokens or [])
        tokens = self._find_staged(wanted)
        # A repeated request must file its photos in the same place as the first attempt.
        suffix = uuid.uuid5(uuid.NAMESPACE_OID, request_id or uuid.uuid4().hex).hex[:8]
        doc_id = self.commit(
            "intake_committed", lambda state, ids: self._build_intake(state, ids, payload, tokens, suffix), request_id=request_id,
        )
        result = self._intake_result(doc_id)
        images = {image["staging_token"]: image for image in self.get_source_document(doc_id)["images"] if image.get("staging_token")}
        lost = [f"{original_name(token)} is no longer available and was not attached." for token in wanted if token not in images]
        return {**result, "warnings": lost + self._file_photos([images[token] for token in tokens if token in images])}

    @staticmethod
    def _build_intake(state: State, ids: Any, payload: dict[str, Any], tokens: list[str], folder_suffix: str) -> Change:
        now, doc_id = utc_now_iso(), new_id()
        names = NamedRecords(state)
        company_name = clean_name(payload.get("company_name"))
        items = payload.get("items") or []
        if not items:
            raise InvalidInput("Add at least one product.")
        stockist = names.contact("stockists", payload.get("stockist_name"))
        company = names.contact("companies", company_name) if company_name else {}
        doc = {
            "doc_id": doc_id,
            "company_id": company.get("company_id"),
            "stockist_id": stockist["stockist_id"],
            "company_name_raw": company_name,
            "stockist_name_raw": stockist["name"],
            "bill_no": clean_text(payload.get("bill_no")),
            "bill_date": require_date(payload.get("bill_date"), "Bill date"),
            "document_type": clean_text(payload.get("document_type")) or "mixed",
            "entry_mode": clean_text(payload.get("entry_mode")).upper() or "MANUAL",
            "ai_provider": clean_text(payload.get("ai_provider")),
            "ai_model": clean_text(payload.get("ai_model")),
            **{key: parse_money(payload.get(key), label) for key, label in (
                ("subtotal", "Subtotal"), ("discount_total", "Discount"), ("tax_total", "Tax"), ("grand_total", "Bill total"),
            )},
            "notes": clean_text(payload.get("notes")),
            "extra_fields": _extra_fields(payload.get("extra_fields")),
            "created_at": now,
        }
        if not payload.get("allow_duplicate"):
            _reject_duplicate(state, doc)

        lines, lots, moves = [], {}, []
        reason = f"Intake {doc['bill_no'] or 'without bill no.'} ({doc['entry_mode']})"
        for number, item in enumerate(items, start=1):
            values = _read_line(item, number, company_name)
            product = names.product(
                values["product_name_raw"], product_id=item.get("matched_product_id"), company_id=doc["company_id"],
                manufacturer=values["manufacturer_raw"], hsn_code=values["hsn_code"], pack_size=values["pack_size"],
            )
            line = {"line_id": new_id(), "doc_id": doc_id, "product_id": product["product_id"], **values, "created_at": now}
            lines.append(line)
            # Lines that differ in batch, expiry or any price are different stock.
            key = (line["product_id"], line["batch_no"], line["expiry_norm"], *(line[field] for field in _LINE_NUMBERS))
            lot = lots.get(key)
            if lot is None:
                lot = lots[key] = {
                    "lot_id": new_id(),
                    "product_id": line["product_id"],
                    "stockist_id": doc["stockist_id"],
                    "company_id": doc["company_id"],
                    "source_doc_id": doc_id,
                    "source_line_id": line["line_id"],
                    **{field: line[field] for field in ("batch_no", "expiry_raw", "expiry_norm", *_LINE_NUMBERS, "pack_size", "hsn_code")},
                    "initial_qty": 0.0,
                    "free_qty": 0.0,
                    "extra_fields": line["extra_fields"],
                    "created_at": now,
                }
            lot["initial_qty"] = round_qty(lot["initial_qty"] + line["qty"])
            lot["free_qty"] = round_qty(lot["free_qty"] + line["free_qty"])
            moves.append(movement(ids, lot["lot_id"], "IN", round_qty(line["qty"] + line["free_qty"]), reason, now, source_doc_id=doc_id))

        computed = round_money(sum(line["line_total"] for line in lines))
        doc["grand_total"] = doc["grand_total"] or computed
        doc["subtotal"] = doc["subtotal"] or doc["grand_total"]
        folder = f"{doc['bill_date'][:7]}/{slugify(company_name, 20)}_{slugify(doc['bill_no'] or 'NoBill', 16)}_{folder_suffix}"
        return Change({
            **names.payload(),
            "doc": doc,
            "images": IntakeOps._image_records(tokens, doc_id, folder, now, new_id),
            "lines": lines,
            "lots": list(lots.values()),
            "movements": moves,
        }, doc_id)

    def _intake_result(self, doc_id: int) -> dict[str, Any]:
        with self._lock:
            state = self._state
            doc = find(state, "source_documents", doc_id)
            lots = [lot for lot in state["stock_lots"].values() if same_id(lot["source_doc_id"], doc["doc_id"])]
            return {
                "doc_id": doc["doc_id"],
                "bill_no": doc["bill_no"],
                "stockist_id": doc["stockist_id"],
                "company_id": doc["company_id"],
                "lots_created": len(lots),
                "items": [
                    {
                        "lot_id": lot["lot_id"],
                        "product_id": lot["product_id"],
                        "product_name": (state["products"].get(str(lot["product_id"])) or {}).get("canonical_name", ""),
                        "batch_no": lot["batch_no"],
                        "expiry_norm": lot["expiry_norm"],
                        "qty_added": round_qty(lot["initial_qty"] + lot["free_qty"]),
                    }
                    for lot in lots
                ],
            }

    # ---------- Saved documents ----------

    def find_duplicate_documents(self, company_name: str, bill_no: str, bill_date: str) -> list[dict[str, Any]]:
        """Earlier intakes with the same bill number (and the same company and date, as far as these are known)."""
        number, company = normalize_text(bill_no), normalize_text(company_name)
        return [
            doc for doc in self.list_source_documents()
            if number and normalize_text(doc["bill_no"]) == number
            and (not company or normalize_text(doc["company_name"]) == company)
            and (not bill_date or doc["bill_date"] == bill_date)
        ]

    def list_source_documents(self) -> list[dict[str, Any]]:
        """Newest first."""
        with self._lock:
            state = self._state
            items = Counter(int(row["doc_id"]) for row in state["source_document_items"].values())
            images = Counter(int(row["doc_id"]) for row in state["source_document_images"].values())
            return [
                {
                    "doc_id": doc["doc_id"],
                    **{key: doc.get(key) or "" for key in ("bill_no", "bill_date", "document_type", "entry_mode", "ai_provider", "ai_model", "created_at")},
                    "grand_total": round_money(doc.get("grand_total")),
                    **_document_names(state, doc),
                    "item_count": items[int(doc["doc_id"])],
                    "image_count": images[int(doc["doc_id"])],
                }
                for doc in sorted(state["source_documents"].values(), key=lambda doc: int(doc["doc_id"]), reverse=True)
            ]

    def get_source_document(self, doc_id: int) -> dict[str, Any]:
        with self._lock:
            state = self._state
            doc = find(state, "source_documents", doc_id)
            if doc is None:
                raise NotFound("This intake record does not exist.")
            result = {**doc, **_document_names(state, doc)}
            result.pop("raw_ai_json", None)
            result["items"] = _rows_of(state, "source_document_items", doc["doc_id"])
            result["images"] = _rows_of(state, "source_document_images", doc["doc_id"])
            return result


def _rows_of(state: State, table: str, doc_id: int) -> list[Record]:
    return sorted((dict(row) for row in state[table].values() if same_id(row["doc_id"], doc_id)), key=lambda row: int(row[TABLES[table]]))


def _document_names(state: State, doc: Record) -> dict[str, str]:
    company = state["companies"].get(str(doc.get("company_id"))) or {}
    stockist = state["stockists"].get(str(doc.get("stockist_id"))) or {}
    return {
        "company_name": company.get("name") or doc.get("company_name_raw") or "",
        "stockist_name": stockist.get("name") or doc.get("stockist_name_raw") or "",
    }


def _reject_duplicate(state: State, doc: Record) -> None:
    """Entering the same bill twice would double the stock."""
    if not doc["bill_no"]:
        return
    for other in state["source_documents"].values():
        if (
            normalize_text(other.get("bill_no")) == normalize_text(doc["bill_no"]) and other.get("bill_date") == doc["bill_date"]
            and same_id(other.get("stockist_id"), doc["stockist_id"]) and same_id(other.get("company_id"), doc["company_id"])
        ):
            raise Conflict(
                f"Bill {doc['bill_no']} dated {doc['bill_date']} has already been saved. Saving it again would add its stock twice.",
                code="duplicate_bill", doc_id=other["doc_id"],
            )
