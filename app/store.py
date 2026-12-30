"""Multi-tenant in-memory + temp-cache store backed by structured Google Drive (zero SQLite).

Schema v2 terminology:
  Company -> Stockist (holds incoming stock) -> Party (buyer receiving Estimated Bills).
Existing schema v1 state (`parties` -> `stockists`, `doctors` -> `parties`) migrates seamlessly once.
"""
from __future__ import annotations

import copy
import json
import math
import mimetypes
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .config import (
    APP_CACHE_DIR,
    COMPACT_EVERY_N_EVENTS,
    DEFAULT_BUSINESS_NAME,
    GDRIVE_CLIENT_ID,
    GDRIVE_CLIENT_SECRET,
    GDRIVE_CONFIGURED,
    GDRIVE_REFRESH_TOKEN,
    GDRIVE_ROOT_FOLDER_ID,
    GDRIVE_ROOT_FOLDER_NAME,
    REMOTE_CHECK_INTERVAL_SEC,
    STORAGE_MODE,
    SYNC_INTERVAL_SEC,
    SYNC_WRITE_THROUGH,
)
from .gdrive_client import GoogleDriveClient

DRIVE_SYSTEM_DIR = "_system"
DRIVE_EVENTS_DIR = "_system/events"
DRIVE_STAGING_DIR = "_system/staging"
DRIVE_STATE_NAME = "state.json"
DRIVE_BILLS_DIR = "bills"
DRIVE_PHOTOS_DIR = "intake_photos"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def slugify_name(value: str | None, max_len: int = 28) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", (value or "").strip()).strip("-")
    return (s[:max_len].strip("-") or "NA")


def normalize_text(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", value.strip()).lower()


def normalize_batch(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", "", value.strip()).upper()


def normalize_expiry(value: str | None) -> str:
    if not value:
        return ""
    s = value.strip()
    if not s:
        return ""
    m = re.match(r"^(\d{4})[-/.](\d{1,2})(?:[-/.]\d{1,2})?$", s)
    if m:
        yr, mo = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12:
            return f"{yr:04d}-{mo:02d}"
    m = re.match(r"^(\d{1,2})[-/.](\d{2,4})$", s)
    if m:
        mo, yr = int(m.group(1)), int(m.group(2))
        if yr < 100:
            yr += 2000
        if 1 <= mo <= 12:
            return f"{yr:04d}-{mo:02d}"
    months = {
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
        "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
    }
    m = re.match(r"^([A-Za-z]{3,4})[-/.\s]+(\d{2,4})$", s)
    if m and m.group(1).lower() in months:
        mo = months[m.group(1).lower()]
        yr = int(m.group(2))
        if yr < 100:
            yr += 2000
        return f"{yr:04d}-{mo:02d}"
    return s.upper()


WRITE_OFF_REASONS = {
    "EXPIRED", "DAMAGED", "RETURNED_TO_SUPPLIER", "THEFT_LOSS", "WRONG_ENTRY", "SAMPLE", "OTHER"
}


def expiry_status(expiry_norm: str, as_of: date | None = None) -> str:
    if not expiry_norm or not re.match(r"^\d{4}-\d{2}$", expiry_norm):
        return "UNKNOWN"
    try:
        yr, mo = map(int, expiry_norm.split("-"))
        if mo == 12:
            exp_date = date(yr, 12, 31)
        else:
            exp_date = date(yr, mo + 1, 1).fromordinal(date(yr, mo + 1, 1).toordinal() - 1)
        days_left = (exp_date - (as_of or date.today())).days
        if days_left < 0:
            return "EXPIRED"
        if days_left <= 90:
            return "NEAR_EXPIRY"
        return "OK"
    except Exception:
        return "UNKNOWN"


def round_money(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        f = float(value)
        if not math.isfinite(f):
            raise ValueError("Invalid numeric value.")
        return round(f, 2)
    except (ValueError, TypeError):
        if isinstance(value, (int, float)):
            raise ValueError("Invalid numeric value.")
        return default


def round_qty(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        f = float(value)
        if not math.isfinite(f):
            raise ValueError("Invalid quantity value.")
        return round(f, 3)
    except (ValueError, TypeError):
        if isinstance(value, (int, float)):
            raise ValueError("Invalid quantity value.")
        return default


def calc_bill_line_amounts(
    qty: float, ptr: float, bonus_pct: float, discount_pct: float, gst_pct: float
) -> dict[str, float]:
    """Gross = qty * PTR; Bonus% applied first, then Discount%, then GST%."""
    gross = qty * ptr
    bonus_amt = gross * (bonus_pct / 100.0)
    after_bonus = gross - bonus_amt
    disc_amt = after_bonus * (discount_pct / 100.0)
    taxable = after_bonus - disc_amt
    tax_amt = taxable * (gst_pct / 100.0)
    return {
        "gross": round_money(gross),
        "bonus_amount": round_money(bonus_amt),
        "discount_amount": round_money(disc_amt),
        "tax_amount": round_money(tax_amt),
        "line_total": round_money(taxable + tax_amt),
    }


def _recompute_payment_totals(bill: dict[str, Any]) -> None:
    net = round_money(bill.get("net_total"))
    credit = round_money(sum(float(cn.get("amount") or 0.0) for cn in bill.get("credit_notes") or []))
    bill["credit_total"] = credit
    effective_net = round_money(max(net - credit, 0.0))
    paid = round_money(sum(float(p.get("amount") or 0.0) for p in bill.get("payments") or []))
    paid = max(paid, 0.0)
    bill["amount_paid"] = paid
    if bill.get("is_void"):
        bill["payment_status"] = "VOID"
    elif paid >= effective_net:
        bill["payment_status"] = "PAID"
    elif paid > 0:
        bill["payment_status"] = "PARTIAL"
    else:
        bill["payment_status"] = "UNPAID"


def _empty_state(business_name: str = "") -> dict[str, Any]:
    now = utc_now_iso()
    return {
        "schema_version": 2,
        "last_event_seq": 0,
        "snapshot_event_seq": 0,
        "counters": {
            "company_id": 0,
            "stockist_id": 0,
            "party_id": 0,
            "product_id": 0,
            "doc_id": 0,
            "image_id": 0,
            "line_id": 0,
            "lot_id": 0,
            "bill_id": 0,
            "bill_number": 0,
            "sale_item_id": 0,
            "payment_id": 0,
            "credit_note_no": 0,
            "movement_id": 0,
            "usage_id": 0,
        },
        "settings": {
            "business_name": business_name or DEFAULT_BUSINESS_NAME,
            "business_address": "",
            "business_phone": "",
            "business_gstin": "",
            "business_dl_no": "",
            "payment_footer": "This is an Estimated Bill issued for payment settlement.",
        },
        "companies": {},
        "stockists": {},          # Formerly `parties` (holds incoming stock from Company)
        "parties": {},            # Formerly `doctors` (receives Estimated Bill for payment)
        "products": {},
        "source_documents": {},
        "source_document_images": {},
        "source_document_items": {},
        "stock_lots": {},
        "sale_bills": {},
        "sale_bill_items": {},
        "stock_movements": [],
        "ai_usage_log": [],
        "updated_at": now,
    }


def migrate_state_v1_to_v2(raw: dict[str, Any]) -> dict[str, Any]:
    """One-time safe migration: v1 (parties=suppliers, doctors=buyers) -> v2 (stockists, parties)."""
    if int(raw.get("schema_version") or 1) >= 2:
        base = _empty_state()
        base.update(raw)
        for k, v in _empty_state()["counters"].items():
            base["counters"].setdefault(k, v)
        return base

    st = _empty_state()
    st["last_event_seq"] = int(raw.get("last_event_seq") or 0)
    st["snapshot_event_seq"] = int(raw.get("snapshot_event_seq") or 0)
    st["settings"] = raw.get("settings") or st["settings"]
    st["companies"] = copy.deepcopy(raw.get("companies") or {})
    st["products"] = copy.deepcopy(raw.get("products") or {})
    st["source_document_images"] = copy.deepcopy(raw.get("source_document_images") or {})
    st["source_document_items"] = copy.deepcopy(raw.get("source_document_items") or {})
    st["stock_movements"] = copy.deepcopy(raw.get("stock_movements") or [])
    st["ai_usage_log"] = copy.deepcopy(raw.get("ai_usage_log") or [])
    st["updated_at"] = raw.get("updated_at") or utc_now_iso()

    old_c = raw.get("counters") or {}
    st["counters"].update(
        {
            "company_id": int(old_c.get("company_id") or 0),
            "stockist_id": int(old_c.get("party_id") or 0),
            "party_id": int(old_c.get("doctor_id") or 0),
            "product_id": int(old_c.get("product_id") or 0),
            "doc_id": int(old_c.get("doc_id") or 0),
            "image_id": int(old_c.get("image_id") or 0),
            "line_id": int(old_c.get("line_id") or 0),
            "lot_id": int(old_c.get("lot_id") or 0),
            "bill_id": int(old_c.get("bill_id") or 0),
            "bill_number": int(old_c.get("bill_number") or 0),
            "sale_item_id": int(old_c.get("sale_item_id") or 0),
            "payment_id": 0,
            "movement_id": int(old_c.get("movement_id") or 0),
            "usage_id": int(old_c.get("usage_id") or 0),
        }
    )

    # old parties -> new stockists
    for k, p in (raw.get("parties") or {}).items():
        nc = copy.deepcopy(p)
        nc["stockist_id"] = int(nc.pop("party_id", k))
        st["stockists"][str(nc["stockist_id"])] = nc

    # old doctors -> new parties
    for k, d in (raw.get("doctors") or {}).items():
        np = copy.deepcopy(d)
        np["party_id"] = int(np.pop("doctor_id", k))
        st["parties"][str(np["party_id"])] = np

    # source_documents & stock_lots: party_id -> stockist_id
    for k, sd in (raw.get("source_documents") or {}).items():
        nsd = copy.deepcopy(sd)
        nsd["stockist_id"] = nsd.pop("party_id", None)
        nsd["stockist_name_raw"] = nsd.pop("party_name_raw", "")
        st["source_documents"][k] = nsd

    for k, lot in (raw.get("stock_lots") or {}).items():
        nl = copy.deepcopy(lot)
        nl["stockist_id"] = nl.pop("party_id", None)
        st["stock_lots"][k] = nl

    # sale_bills: old party_id->stockist_id, old doctor_id->party_id, add payments & modification_log
    pay_id = 0
    for k, b in (raw.get("sale_bills") or {}).items():
        nb = copy.deepcopy(b)
        old_stockist = nb.pop("party_id", None)
        old_party = nb.pop("doctor_id", None)
        nb["stockist_id"] = old_stockist
        nb["party_id"] = old_party
        nb.setdefault("bonus_total", 0.0)
        nb.setdefault("revision_no", 1)
        nb.setdefault("modification_log", [])
        payments = list(nb.get("payments") or [])
        amt = round_money(nb.get("amount_paid"))
        if not payments and amt > 0:
            pay_id += 1
            payments.append(
                {
                    "payment_id": pay_id,
                    "date": nb.get("bill_date") or date.today().isoformat(),
                    "amount": amt,
                    "method": "Cash/Other",
                    "reference": "",
                    "note": nb.get("payment_notes") or "Initial payment (migrated)",
                    "recorded_by": "Owner",
                    "is_reversal": False,
                    "reverses_payment_id": None,
                    "created_at": nb.get("updated_at") or nb.get("created_at") or utc_now_iso(),
                }
            )
        nb["payments"] = payments
        _recompute_payment_totals(nb)
        st["sale_bills"][k] = nb
    st["counters"]["payment_id"] = pay_id

    for k, si in (raw.get("sale_bill_items") or {}).items():
        nsi = copy.deepcopy(si)
        if "ptr" not in nsi:
            nsi["ptr"] = round_money(nsi.pop("rate", 0))
        nsi.setdefault("bonus_pct", 0.0)
        nsi.setdefault("bonus_amount", 0.0)
        st["sale_bill_items"][k] = nsi

    st["schema_version"] = 2
    return st


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


class InventoryStore:
    """Fast per-tenant store with isolated cache dir & Drive folder prefix."""

    def __init__(
        self,
        tenant_id: str = "default",
        drive_client: GoogleDriveClient | None = None,
        start_worker: bool = True,
        write_through: bool | None = None,
        cache_base_dir: Path | None = None,
        business_name: str = "",
    ) -> None:
        self.tenant_id = tenant_id or "default"
        # Existing "default" workspace stays right in root folders so zero existing Drive files move!
        self.remote_prefix = "" if self.tenant_id == "default" else f"tenants/{self.tenant_id}"
        self.cache_dir = (cache_base_dir or (APP_CACHE_DIR / "tenants" / self.tenant_id))
        self.uploads_dir = self.cache_dir / "uploads"
        self.staging_dir = self.uploads_dir / "_staging"
        self.bills_dir = self.cache_dir / "bills"
        self.events_cache_dir = self.cache_dir / "events_pending"
        self.state_cache_file = self.cache_dir / "state_cache.json"
        self.pending_files_manifest = self.cache_dir / "pending_uploads.json"
        for d in (self.cache_dir, self.uploads_dir, self.staging_dir, self.bills_dir, self.events_cache_dir):
            d.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._sync_event = threading.Event()
        self._stop_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._state: dict[str, Any] = _empty_state(business_name=business_name)
        self._pending_files: list[dict[str, Any]] = []
        self._pending_staging_deletes: list[str] = []
        self._state_file_id: str = ""
        self._syncing = False
        self._last_sync_at = ""
        self._last_pull_ts = 0.0
        self._last_error = ""
        self._total_events_synced = 0
        self._initialized = False
        self.write_through = SYNC_WRITE_THROUGH if write_through is None else write_through
        self._start_worker = start_worker and (not self.write_through)
        self.drive: GoogleDriveClient | None = drive_client
        self.mode = "gdrive" if drive_client is not None else "local_temp"

    def _rpath(self, rel: str) -> str:
        clean = rel.strip("/")
        return f"{self.remote_prefix}/{clean}" if self.remote_prefix else clean

    def init(self) -> None:
        with self._lock:
            if self._initialized:
                return
            self._load_pending_files_manifest()
            loaded = False
            needs_migration_compact = False

            if self.drive is not None:
                try:
                    needs_migration_compact = self._pull_from_drive()
                    loaded = True
                    self._last_sync_at = utc_now_iso()
                    self._last_pull_ts = time.time()
                    self._last_error = ""
                except Exception as exc:
                    self._last_error = f"Initial Drive pull failed (using local cache): {exc}"

            if not loaded and self.state_cache_file.exists():
                try:
                    raw = json.loads(self.state_cache_file.read_text(encoding="utf-8"))
                    if int(raw.get("schema_version") or 1) < 2:
                        needs_migration_compact = True
                    self._state = migrate_state_v1_to_v2(raw)
                except Exception:
                    self._state = _empty_state()

            self._replay_local_pending_events()
            _atomic_write_json(self.state_cache_file, self._state)
            self._initialized = True

        if needs_migration_compact and self.drive is not None:
            try:
                self.sync_now(force_compact=True)
            except Exception:
                pass

        if self._start_worker and self.drive is not None and self._worker is None:
            self._stop_event.clear()
            self._worker = threading.Thread(target=self._sync_loop, name=f"gdrive-sync-{self.tenant_id}", daemon=True)
            self._worker.start()

    def shutdown(self) -> None:
        if self.drive is not None:
            try:
                self.sync_now(force_compact=self._uncompacted_event_count() > 0)
            except Exception:
                pass
        self._stop_event.set()
        self._sync_event.set()
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=5.0)
        self._worker = None

    def _load_pending_files_manifest(self) -> None:
        if self.pending_files_manifest.exists():
            try:
                self._pending_files = json.loads(self.pending_files_manifest.read_text(encoding="utf-8"))
            except Exception:
                self._pending_files = []

    def _save_pending_files_manifest(self) -> None:
        _atomic_write_json(self.pending_files_manifest, self._pending_files)

    def _pull_from_drive(self) -> bool:
        """Pull state + replay events. Returns True if schema v1->v2 migration occurred."""
        assert self.drive is not None
        self.drive.ensure_root_folder()
        sys_dir = self._rpath(DRIVE_SYSTEM_DIR)
        events_dir = self._rpath(DRIVE_EVENTS_DIR)
        state_file = self.drive.find_file(DRIVE_STATE_NAME, sys_dir)
        migrated = False
        if state_file:
            self._state_file_id = state_file["id"]
            loaded = json.loads(self.drive.download_bytes(state_file["id"]).decode("utf-8"))
            drive_meta = loaded.pop("drive_meta", None) or {}
            if drive_meta.get("folder_cache"):
                self.drive.seed_folder_cache(drive_meta["folder_cache"])
            old_ver = int(loaded.get("schema_version") or 1)
            raw_before_replay = loaded
            if old_ver >= 2:
                self._state = migrate_state_v1_to_v2(loaded)
                seen_seq = int(self._state.get("last_event_seq", 0))
            else:
                seen_seq = int(raw_before_replay.get("last_event_seq") or 0)
        else:
            raw_before_replay = _empty_state()
            old_ver = 2
            seen_seq = 0

        event_files = self.drive.list_files(events_dir)
        to_fetch = []
        for ef in sorted(event_files, key=lambda f: f.get("name", "")):
            m = re.match(r"^(\d+)_", ef.get("name", ""))
            seq_hint = int(m.group(1)) if m else 0
            if seq_hint and seq_hint <= seen_seq:
                continue
            to_fetch.append(ef)

        downloaded: list[bytes] = []
        if to_fetch:
            if len(to_fetch) == 1:
                downloaded = [self.drive.download_bytes(to_fetch[0]["id"])]
            else:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    downloaded = list(pool.map(lambda f: self.drive.download_bytes(f["id"]), to_fetch))

        if old_ver < 2:
            # Replay any v1 events onto v1 state FIRST, THEN run single clean v1->v2 migration!
            self._state = raw_before_replay
            for ev_bytes in downloaded:
                ev = json.loads(ev_bytes.decode("utf-8"))
                self._apply_event(ev, legacy_v1=True)
            self._state = migrate_state_v1_to_v2(self._state)
            migrated = True
        else:
            for ev_bytes in downloaded:
                ev = json.loads(ev_bytes.decode("utf-8"))
                # Handle mixed transition if a v1 event arrives after snapshot
                if int(ev.get("schema_version") or 1) < 2 and ev.get("type") in ("intake_committed", "sale_created"):
                    self._apply_event(ev, translate_v1_to_v2=True)
                else:
                    self._apply_event(ev)
        return migrated

    def _replay_local_pending_events(self) -> None:
        for p in sorted(self.events_cache_dir.glob("*.json")):
            try:
                ev = json.loads(p.read_text(encoding="utf-8"))
                if int(ev.get("seq", 0)) > int(self._state.get("last_event_seq", 0)):
                    self._apply_event(ev)
            except Exception:
                continue

    def _uncompacted_event_count(self) -> int:
        return int(self._state.get("last_event_seq", 0)) - int(self._state.get("snapshot_event_seq", 0))

    def get_last_event_seq(self) -> int:
        with self._lock:
            return int(self._state.get("last_event_seq", 0))

    def ensure_ready(self, check_remote: bool = False, min_seq: int = 0) -> None:
        if not self._initialized:
            self.init()
        if not (self.write_through and self.drive is not None):
            return
        local_seq = self.get_last_event_seq()
        force_pull = min_seq > local_seq
        stale_check = check_remote and (time.time() - self._last_pull_ts > REMOTE_CHECK_INTERVAL_SEC)
        if not (force_pull or stale_check):
            return
        with self._lock:
            try:
                event_files = self.drive.list_files(self._rpath(DRIVE_EVENTS_DIR))
                seen_seq = int(self._state.get("last_event_seq", 0))
                new_efs = [
                    ef for ef in event_files
                    if not ((m := re.match(r"^(\d+)_", ef.get("name", ""))) and int(m.group(1)) <= seen_seq)
                ]
                for ef in sorted(new_efs, key=lambda f: f.get("name", "")):
                    self._apply_event(json.loads(self.drive.download_bytes(ef["id"]).decode("utf-8")))
                # If another serverless instance compacted state.json & deleted event files, re-pull snapshot
                if min_seq > int(self._state.get("last_event_seq", 0)):
                    self._pull_from_drive()
                self._last_pull_ts = time.time()
            except Exception:
                pass

    def flush_if_write_through(self) -> None:
        if self.write_through and self.drive is not None:
            self.sync_now(force_compact=False)

    def _record_event(
        self, event_type: str, payload: dict[str, Any], sync_immediately: bool = True
    ) -> dict[str, Any]:
        seq = int(self._state.get("last_event_seq", 0)) + 1
        event = {
            "schema_version": 2,
            "seq": seq,
            "event_id": uuid.uuid4().hex[:12],
            "type": event_type,
            "timestamp": utc_now_iso(),
            "payload": payload,
        }
        ev_file = self.events_cache_dir / f"{seq:08d}_{event['event_id']}.json"
        if self.drive is not None:
            _atomic_write_json(ev_file, event)
        self._apply_event(event)
        _atomic_write_json(self.state_cache_file, self._state)
        if self.write_through and self.drive is not None:
            if sync_immediately:
                self.sync_now(force_compact=False)
        else:
            self._sync_event.set()
        return event

    def _apply_event(
        self, event: dict[str, Any], legacy_v1: bool = False, translate_v1_to_v2: bool = False
    ) -> None:
        seq = int(event["seq"])
        if seq <= int(self._state.get("last_event_seq", 0)):
            return
        etype = event["type"]
        p = event["payload"]
        s = self._state

        if etype == "update_settings":
            s["settings"].update(p["updates"])

        elif etype == "intake_committed":
            for ent_key, id_field, item in p.get("new_entities", []):
                if translate_v1_to_v2 and ent_key == "parties":
                    item = copy.deepcopy(item)
                    item["stockist_id"] = item.pop("party_id")
                    s["stockists"][str(item["stockist_id"])] = item
                else:
                    s[ent_key][str(item[id_field])] = item
            for prod in p.get("new_or_updated_products", []):
                s["products"][str(prod["product_id"])] = prod
            doc = copy.deepcopy(p["doc"])
            if translate_v1_to_v2:
                doc["stockist_id"] = doc.pop("party_id", None)
                doc["stockist_name_raw"] = doc.pop("party_name_raw", "")
            s["source_documents"][str(doc["doc_id"])] = doc
            for img in p.get("images", []):
                s["source_document_images"][str(img["image_id"])] = img
            for line in p.get("lines", []):
                s["source_document_items"][str(line["line_id"])] = line
            for lot in p.get("lots", []):
                lc = copy.deepcopy(lot)
                if translate_v1_to_v2:
                    lc["stockist_id"] = lc.pop("party_id", None)
                s["stock_lots"][str(lc["lot_id"])] = lc
            for mv in p.get("movements", []):
                s["stock_movements"].append(mv)
            for c_name, c_val in p.get("counters", {}).items():
                mapped = "stockist_id" if (translate_v1_to_v2 and c_name == "party_id") else ("party_id" if (translate_v1_to_v2 and c_name == "doctor_id") else c_name)
                s["counters"][mapped] = max(int(s["counters"].get(mapped, 0)), int(c_val))

        elif etype == "catalog_saved":
            table_key = p["table_key"]
            id_col = p["id_col"]
            rec = p["record"]
            s[table_key][str(rec[id_col])] = rec
            if p.get("counter_val"):
                s["counters"][id_col] = max(int(s["counters"].get(id_col, 0)), int(p["counter_val"]))

        elif etype == "catalog_deleted":
            s[p["table_key"]].pop(str(p["id_val"]), None)

        elif etype == "stock_adjusted":
            s["stock_movements"].append(p["movement"])
            s["counters"]["movement_id"] = max(int(s["counters"]["movement_id"]), int(p["movement"]["movement_id"]))

        elif etype == "lot_modified":
            for ent_key, id_field, item in p.get("new_entities", []):
                s[ent_key][str(item[id_field])] = item
            for prod in p.get("new_or_updated_products", []):
                s["products"][str(prod["product_id"])] = prod
            lot = p["lot"]
            s["stock_lots"][str(lot["lot_id"])] = lot
            if p.get("movement"):
                s["stock_movements"].append(p["movement"])
            for c_name, c_val in p.get("counters", {}).items():
                s["counters"][c_name] = max(int(s["counters"].get(c_name, 0)), int(c_val))

        elif etype == "sale_created":
            for ent_key, id_field, item in p.get("new_entities", []):
                if translate_v1_to_v2 and ent_key == "doctors":
                    item = copy.deepcopy(item)
                    item["party_id"] = item.pop("doctor_id")
                    s["parties"][str(item["party_id"])] = item
                elif translate_v1_to_v2 and ent_key == "parties":
                    item = copy.deepcopy(item)
                    item["stockist_id"] = item.pop("party_id")
                    s["stockists"][str(item["stockist_id"])] = item
                else:
                    s[ent_key][str(item[id_field])] = item
            bill = copy.deepcopy(p["bill"])
            if translate_v1_to_v2:
                old_stk = bill.pop("party_id", None)
                old_pty = bill.pop("doctor_id", None)
                bill["stockist_id"] = old_stk
                bill["party_id"] = old_pty
                bill.setdefault("bonus_total", 0.0)
                bill.setdefault("revision_no", 1)
                bill.setdefault("payments", [])
                bill.setdefault("modification_log", [])
            s["sale_bills"][str(bill["bill_id"])] = bill
            for it in p.get("items", []):
                ic = copy.deepcopy(it)
                if translate_v1_to_v2 and "ptr" not in ic:
                    ic["ptr"] = round_money(ic.pop("rate", 0))
                    ic.setdefault("bonus_pct", 0.0)
                    ic.setdefault("bonus_amount", 0.0)
                s["sale_bill_items"][str(ic["sale_item_id"])] = ic
            for mv in p.get("movements", []):
                s["stock_movements"].append(mv)
            for c_name, c_val in p.get("counters", {}).items():
                mapped = "stockist_id" if (translate_v1_to_v2 and c_name == "party_id") else ("party_id" if (translate_v1_to_v2 and c_name == "doctor_id") else c_name)
                s["counters"][mapped] = max(int(s["counters"].get(mapped, 0)), int(c_val))

        elif etype == "sale_pdf_updated":
            bid = str(p["bill_id"])
            if bid in s["sale_bills"]:
                s["sale_bills"][bid]["pdf_rel_path"] = p["pdf_rel_path"]
                s["sale_bills"][bid]["updated_at"] = p["updated_at"]

        elif etype == "payment_recorded":
            bid = str(p["bill_id"])
            if bid in s["sale_bills"]:
                b = s["sale_bills"][bid]
                b.setdefault("payments", []).append(p["payment"])
                _recompute_payment_totals(b)
                b["updated_at"] = p["updated_at"]
                s["counters"]["payment_id"] = max(int(s["counters"].get("payment_id", 0)), int(p["payment"]["payment_id"]))

        elif etype == "sale_return_recorded":
            bid = str(p["bill_id"])
            if bid in s["sale_bills"]:
                b = s["sale_bills"][bid]
                b.setdefault("credit_notes", []).append(p["credit_note"])
                _recompute_payment_totals(b)
                b["updated_at"] = p["updated_at"]
            for mv in p.get("movements", []):
                s["stock_movements"].append(mv)
            for c_name, c_val in p.get("counters", {}).items():
                s["counters"][c_name] = max(int(s["counters"].get(c_name, 0)), int(c_val))

        elif etype == "payment_updated":
            # Legacy v1 event compatibility
            bid = str(p["bill_id"])
            if bid in s["sale_bills"]:
                b = s["sale_bills"][bid]
                b["amount_paid"] = p["amount_paid"]
                b["payment_status"] = p["payment_status"]
                b["payment_notes"] = p.get("payment_notes", "")
                b["updated_at"] = p["updated_at"]

        elif etype == "sale_modified":
            for ent_key, id_field, item in p.get("new_entities", []):
                s[ent_key][str(item[id_field])] = item
            bid = str(p["bill"]["bill_id"])
            s["sale_bills"][bid] = p["bill"]
            # Replace line items for this bill only
            for k in [k for k, v in s["sale_bill_items"].items() if int(v["bill_id"]) == int(bid)]:
                del s["sale_bill_items"][k]
            for it in p["items"]:
                s["sale_bill_items"][str(it["sale_item_id"])] = it
            for mv in p.get("movements", []):
                s["stock_movements"].append(mv)
            for c_name, c_val in p.get("counters", {}).items():
                s["counters"][c_name] = max(int(s["counters"].get(c_name, 0)), int(c_val))

        elif etype == "sale_voided":
            bid = str(p["bill_id"])
            if bid in s["sale_bills"]:
                b = s["sale_bills"][bid]
                b["is_void"] = 1
                b["payment_status"] = "VOID"
                b["void_reason"] = p["void_reason"]
                b["updated_at"] = p["updated_at"]
            for mv in p.get("movements", []):
                s["stock_movements"].append(mv)
            s["counters"]["movement_id"] = max(int(s["counters"]["movement_id"]), int(p["max_movement_id"]))

        elif etype == "ai_usage_logged":
            s["ai_usage_log"].append(p["entry"])
            s["counters"]["usage_id"] = max(int(s["counters"]["usage_id"]), int(p["entry"]["usage_id"]))

        s["last_event_seq"] = seq
        s["updated_at"] = event["timestamp"]

    # ---------- Fast Parallel Drive Sync ----------

    def queue_file_upload(
        self, local_path: Path, remote_folder: str, remote_name: str, mime_type: str = "", overwrite: bool = False
    ) -> None:
        if self.drive is None:
            return
        if not mime_type:
            mime_type = mimetypes.guess_type(remote_name)[0] or "application/octet-stream"
        full_remote = self._rpath(remote_folder)
        with self._lock:
            entry = {
                "local_path": str(local_path),
                "remote_folder": full_remote,
                "remote_name": remote_name,
                "mime_type": mime_type,
                "overwrite": bool(overwrite),
            }
            self._pending_files = [
                x for x in self._pending_files
                if not (x["remote_folder"] == full_remote and x["remote_name"] == remote_name)
            ]
            self._pending_files.append(entry)
            self._save_pending_files_manifest()
        self._sync_event.set()

    def queue_staging_delete(self, token: str) -> None:
        if self.drive is None or not token:
            return
        with self._lock:
            self._pending_staging_deletes.append(token)

    def _sync_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            self._sync_event.wait(timeout=SYNC_INTERVAL_SEC)
            self._sync_event.clear()
            if self._stop_event.is_set():
                break
            try:
                did = self.sync_now(force_compact=False)
                backoff = 1.0 if did or not self._last_error else backoff
            except Exception as exc:
                self._last_error = str(exc)
                time.sleep(min(backoff, 30.0))
                backoff = min(backoff * 2, 30.0)

    def sync_now(self, force_compact: bool = False) -> bool:
        if self.drive is None:
            return False
        with self._lock:
            if self._syncing:
                return False
            self._syncing = True
            pending_events = sorted(self.events_cache_dir.glob("*.json"))
            pending_files = list(self._pending_files)
            staging_deletes = list(self._pending_staging_deletes)
            self._pending_staging_deletes.clear()

        did_work = False
        events_dir = self._rpath(DRIVE_EVENTS_DIR)
        sys_dir = self._rpath(DRIVE_SYSTEM_DIR)
        staging_dir = self._rpath(DRIVE_STAGING_DIR)
        try:
            def _upload_event(ev_path: Path) -> None:
                self.drive.upload_bytes(
                    name=ev_path.name,
                    folder_rel_path=events_dir,
                    content=ev_path.read_bytes(),
                    mime_type="application/json",
                    overwrite=False,
                )
                ev_path.unlink(missing_ok=True)

            def _upload_media(item: dict[str, Any]) -> None:
                lp = Path(item["local_path"])
                if lp.exists():
                    self.drive.upload_file(
                        local_path=lp,
                        folder_rel_path=item["remote_folder"],
                        remote_name=item["remote_name"],
                        mime_type=item["mime_type"],
                        overwrite=bool(item.get("overwrite", False)),
                    )

            def _delete_staging(tok: str) -> None:
                meta = self.drive.find_file(tok, staging_dir)
                if meta:
                    self.drive.delete_file(meta["id"])

            if pending_events or pending_files:
                needed = {events_dir} if pending_events else set()
                for it in pending_files:
                    needed.add(it["remote_folder"])
                for fpath in sorted(needed):
                    self.drive.ensure_folder_path(fpath)
                with ThreadPoolExecutor(max_workers=4) as pool:
                    ev_futs = [pool.submit(_upload_event, ep) for ep in pending_events]
                    file_futs = [pool.submit(_upload_media, it) for it in pending_files]
                    for fut in ev_futs:
                        fut.result()
                        with self._lock:
                            self._total_events_synced += 1
                    for fut in file_futs:
                        fut.result()
                did_work = True
                if pending_files:
                    done_keys = {(it["remote_folder"], it["remote_name"]) for it in pending_files}
                    with self._lock:
                        self._pending_files = [
                            x for x in self._pending_files
                            if (x["remote_folder"], x["remote_name"]) not in done_keys
                        ]
                        self._save_pending_files_manifest()

            if staging_deletes:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    for tok in staging_deletes:
                        pool.submit(_delete_staging, tok)

            with self._lock:
                uncompacted = self._uncompacted_event_count()
                need_compact = force_compact or uncompacted >= COMPACT_EVERY_N_EVENTS
                if need_compact:
                    snap_seq = int(self._state.get("last_event_seq", 0))
                    snap_copy = copy.deepcopy(self._state)
                    snap_copy["snapshot_event_seq"] = snap_seq
                    snap_copy["drive_meta"] = {"folder_cache": self.drive.export_folder_cache()}
                    snap_bytes = json.dumps(snap_copy, ensure_ascii=False).encode("utf-8")
                    known_state_id = self._state_file_id
                else:
                    snap_bytes = b""
                    snap_seq = 0
                    known_state_id = ""

            if need_compact and snap_bytes:
                res = self.drive.upload_bytes(
                    name=DRIVE_STATE_NAME,
                    folder_rel_path=sys_dir,
                    content=snap_bytes,
                    mime_type="application/json",
                    overwrite=True,
                    file_id=known_state_id,
                )
                with self._lock:
                    if res.get("id"):
                        self._state_file_id = res["id"]
                    self._state["snapshot_event_seq"] = snap_seq
                    _atomic_write_json(self.state_cache_file, self._state)
                stale = [
                    ef["id"]
                    for ef in self.drive.list_files(events_dir)
                    if (m := re.match(r"^(\d+)_", ef.get("name", ""))) and int(m.group(1)) <= snap_seq
                ]
                if stale:
                    with ThreadPoolExecutor(max_workers=4) as pool:
                        list(pool.map(self.drive.delete_file, stale))
                did_work = True

            with self._lock:
                self._last_sync_at = utc_now_iso()
                self._last_pull_ts = time.time()
                self._last_error = ""
            return did_work
        except Exception as exc:
            with self._lock:
                self._last_error = str(exc)
            raise
        finally:
            with self._lock:
                self._syncing = False

    def fetch_remote_file_to_cache(self, local_dest: Path, remote_folder: str, remote_name: str) -> Path | None:
        if local_dest.exists():
            return local_dest
        if self.drive is None:
            return None
        meta = self.drive.find_file(remote_name, self._rpath(remote_folder))
        if not meta:
            return None
        data = self.drive.download_bytes(meta["id"])
        local_dest.parent.mkdir(parents=True, exist_ok=True)
        local_dest.write_bytes(data)
        return local_dest

    def get_sync_status(self) -> dict[str, Any]:
        with self._lock:
            pending_ev = len(list(self.events_cache_dir.glob("*.json"))) if self.drive is not None else 0
            pending_f = len(self._pending_files)
            if self.drive is None:
                status = "local_only"
            elif self._syncing:
                status = "syncing"
            elif self._last_error:
                status = "error"
            elif pending_ev > 0 or pending_f > 0:
                status = "pending"
            else:
                status = "synced"
            return {
                "tenant_id": self.tenant_id,
                "mode": self.mode,
                "gdrive_connected": self.drive is not None,
                "status": status,
                "pending_events": pending_ev,
                "pending_files": pending_f,
                "last_event_seq": int(self._state.get("last_event_seq", 0)),
                "snapshot_event_seq": int(self._state.get("snapshot_event_seq", 0)),
                "total_events_synced": self._total_events_synced,
                "last_sync_at": self._last_sync_at,
                "last_error": self._last_error,
            }

    # ---------- Read Helpers ----------

    def _lot_available(self, lot_id: int) -> float:
        return round_qty(sum(float(mv["qty_delta"]) for mv in self._state["stock_movements"] if int(mv["lot_id"]) == lot_id))

    def _lot_balances_map(self) -> dict[int, float]:
        bal: dict[int, float] = {}
        for mv in self._state["stock_movements"]:
            lid = int(mv["lot_id"])
            bal[lid] = bal.get(lid, 0.0) + float(mv["qty_delta"])
        return {k: round_qty(v) for k, v in bal.items()}

    def get_settings(self) -> dict[str, str]:
        with self._lock:
            return dict(self._state["settings"])

    def update_settings(self, updates: dict[str, str]) -> dict[str, str]:
        allowed = {"business_name", "business_address", "business_phone", "business_gstin", "business_dl_no", "payment_footer"}
        clean = {k: str(v).strip() for k, v in updates.items() if k in allowed and v is not None}
        with self._lock:
            if clean:
                self._record_event("update_settings", {"updates": clean})
            return dict(self._state["settings"])

    def export_backup_data(self) -> dict[str, Any]:
        with self._lock:
            snap = copy.deepcopy(self._state)
            snap["exported_at"] = utc_now_iso()
            return snap

    def get_meta(self) -> dict[str, Any]:
        with self._lock:
            s = self._state
            comp_by_norm = {
                normalize_text(c.get("name")): int(c["company_id"])
                for c in s["companies"].values()
                if c.get("name")
            }
            products_out = []
            for pr in s["products"].values():
                cid = pr.get("company_id")
                if not cid and pr.get("manufacturer"):
                    cid = comp_by_norm.get(normalize_text(pr.get("manufacturer")))
                products_out.append(
                    {
                        "product_id": pr["product_id"],
                        "canonical_name": pr["canonical_name"],
                        "company_id": int(cid) if cid else None,
                        "manufacturer": pr.get("manufacturer", ""),
                        "pack_size": pr.get("pack_size", ""),
                        "hsn_code": pr.get("hsn_code", ""),
                    }
                )
            return {
                "companies": sorted(
                    [
                        {
                            "company_id": c["company_id"],
                            "name": c["name"],
                            "phone": c.get("phone", ""),
                            "address": c.get("address", ""),
                            "gstin": c.get("gstin", ""),
                            "dl_no": c.get("dl_no", ""),
                        }
                        for c in s["companies"].values()
                    ],
                    key=lambda x: x["name"].lower(),
                ),
                "stockists": sorted(
                    [
                        {
                            "stockist_id": st["stockist_id"],
                            "name": st["name"],
                            "phone": st.get("phone", ""),
                            "address": st.get("address", ""),
                            "gstin": st.get("gstin", ""),
                            "dl_no": st.get("dl_no", ""),
                        }
                        for st in s["stockists"].values()
                    ],
                    key=lambda x: x["name"].lower(),
                ),
                "parties": sorted(
                    [
                        {
                            "party_id": p["party_id"],
                            "name": p["name"],
                            "clinic_name": p.get("clinic_name", ""),
                            "phone": p.get("phone", ""),
                            "gstin": p.get("gstin", ""),
                            "dl_no": p.get("dl_no", ""),
                        }
                        for p in s["parties"].values()
                    ],
                    key=lambda x: x["name"].lower(),
                ),
                "products": sorted(products_out, key=lambda x: x["canonical_name"].lower()),
                "settings": dict(s["settings"]),
            }

    # ---------- Master Catalog CRUD ----------

    def save_company(
        self, name: str, phone: str = "", address: str = "", gstin: str = "", dl_no: str = "", company_id: int | None = None
    ) -> dict[str, Any]:
        clean = re.sub(r"\s+", " ", (name or "").strip())
        if not clean:
            raise ValueError("Company name is required.")
        norm = normalize_text(clean)
        with self._lock:
            for existing in self._state["companies"].values():
                if int(existing["company_id"]) != int(company_id or 0) and existing.get("normalized_name") == norm:
                    raise ValueError(f"Company '{existing['name']}' already exists.")
            if company_id:
                cur = self._state["companies"].get(str(company_id))
                if not cur:
                    raise ValueError("Company not found.")
                rec = copy.deepcopy(cur)
                rec["name"] = clean
                rec["normalized_name"] = norm
                rec["phone"] = phone.strip()
                rec["address"] = address.strip()
                rec["gstin"] = gstin.strip().upper()
                rec["dl_no"] = dl_no.strip()
                cval = None
            else:
                new_id = int(self._state["counters"]["company_id"]) + 1
                rec = {
                    "company_id": new_id,
                    "name": clean,
                    "normalized_name": norm,
                    "phone": phone.strip(),
                    "gstin": gstin.strip().upper(),
                    "dl_no": dl_no.strip(),
                    "address": address.strip(),
                    "notes": "",
                    "created_at": utc_now_iso(),
                }
                cval = new_id
            self._record_event("catalog_saved", {"table_key": "companies", "id_col": "company_id", "record": rec, "counter_val": cval})
            return rec

    def delete_company(self, company_id: int) -> None:
        with self._lock:
            if str(company_id) not in self._state["companies"]:
                raise ValueError("Company not found.")
            comp_norm = normalize_text(self._state["companies"][str(company_id)].get("name"))
            if any(int(l.get("company_id") or 0) == int(company_id) for l in self._state["stock_lots"].values()):
                raise ValueError("Cannot delete: this company is used by stock lots.")
            if any(int(sd.get("company_id") or 0) == int(company_id) for sd in self._state["source_documents"].values()):
                raise ValueError("Cannot delete: this company is used by intake docs.")
            if any(
                int(pr.get("company_id") or 0) == int(company_id)
                or (not pr.get("company_id") and normalize_text(pr.get("manufacturer")) == comp_norm)
                for pr in self._state["products"].values()
            ):
                raise ValueError("Remove products under this company first.")
            self._record_event("catalog_deleted", {"table_key": "companies", "id_val": int(company_id)})

    def save_product(
        self,
        name: str,
        company_id: int | None = None,
        hsn_code: str = "",
        pack_size: str = "",
        product_id: int | None = None,
    ) -> dict[str, Any]:
        clean = re.sub(r"\s+", " ", (name or "").strip())
        if not clean:
            raise ValueError("Product name is required.")
        norm = normalize_text(clean)
        with self._lock:
            mfg = ""
            cid_val: int | None = None
            if company_id:
                comp = self._state["companies"].get(str(company_id))
                if not comp:
                    raise ValueError("Selected company not found.")
                cid_val = int(company_id)
                mfg = comp.get("name", "")
            for existing in self._state["products"].values():
                if int(existing["product_id"]) != int(product_id or 0) and existing.get("normalized_name") == norm:
                    raise ValueError(f"Product '{existing['canonical_name']}' already exists.")
            now = utc_now_iso()
            if product_id:
                cur = self._state["products"].get(str(product_id))
                if not cur:
                    raise ValueError("Product not found.")
                rec = copy.deepcopy(cur)
                rec["canonical_name"] = clean
                rec["normalized_name"] = norm
                rec["company_id"] = cid_val
                rec["manufacturer"] = mfg
                rec["hsn_code"] = hsn_code.strip()
                rec["pack_size"] = pack_size.strip()
                rec["updated_at"] = now
                cval = None
            else:
                new_id = int(self._state["counters"]["product_id"]) + 1
                rec = {
                    "product_id": new_id,
                    "canonical_name": clean,
                    "normalized_name": norm,
                    "company_id": cid_val,
                    "manufacturer": mfg,
                    "hsn_code": hsn_code.strip(),
                    "pack_size": pack_size.strip(),
                    "category": "",
                    "aliases": [],
                    "created_at": now,
                    "updated_at": now,
                }
                cval = new_id
            self._record_event("catalog_saved", {"table_key": "products", "id_col": "product_id", "record": rec, "counter_val": cval})
            return rec

    def delete_product(self, product_id: int) -> None:
        with self._lock:
            if str(product_id) not in self._state["products"]:
                raise ValueError("Product not found.")
            if any(int(l.get("product_id") or 0) == int(product_id) for l in self._state["stock_lots"].values()):
                raise ValueError("Cannot delete: this product is used by stock lots.")
            if any(int(it.get("product_id") or 0) == int(product_id) for it in self._state["source_document_items"].values()):
                raise ValueError("Cannot delete: this product is used by intake docs.")
            self._record_event("catalog_deleted", {"table_key": "products", "id_val": int(product_id)})

    def save_stockist(
        self, name: str, phone: str = "", address: str = "", gstin: str = "", dl_no: str = "", stockist_id: int | None = None
    ) -> dict[str, Any]:
        clean = re.sub(r"\s+", " ", (name or "").strip())
        if not clean:
            raise ValueError("Stockist name is required.")
        norm = normalize_text(clean)
        with self._lock:
            for existing in self._state["stockists"].values():
                if int(existing["stockist_id"]) != int(stockist_id or 0) and existing.get("normalized_name") == norm:
                    raise ValueError(f"Stockist '{existing['name']}' already exists.")
            if stockist_id:
                cur = self._state["stockists"].get(str(stockist_id))
                if not cur:
                    raise ValueError("Stockist not found.")
                rec = copy.deepcopy(cur)
                rec["name"] = clean
                rec["normalized_name"] = norm
                rec["phone"] = phone.strip()
                rec["address"] = address.strip()
                rec["gstin"] = gstin.strip().upper()
                rec["dl_no"] = dl_no.strip()
                cval = None
            else:
                new_id = int(self._state["counters"]["stockist_id"]) + 1
                rec = {
                    "stockist_id": new_id,
                    "name": clean,
                    "normalized_name": norm,
                    "phone": phone.strip(),
                    "gstin": gstin.strip().upper(),
                    "dl_no": dl_no.strip(),
                    "address": address.strip(),
                    "notes": "",
                    "created_at": utc_now_iso(),
                }
                cval = new_id
            self._record_event("catalog_saved", {"table_key": "stockists", "id_col": "stockist_id", "record": rec, "counter_val": cval})
            return rec

    def delete_stockist(self, stockist_id: int) -> None:
        with self._lock:
            if str(stockist_id) not in self._state["stockists"]:
                raise ValueError("Stockist not found.")
            if any(int(l.get("stockist_id") or 0) == int(stockist_id) for l in self._state["stock_lots"].values()):
                raise ValueError("Cannot delete: this stockist has stock lots.")
            if any(int(sd.get("stockist_id") or 0) == int(stockist_id) for sd in self._state["source_documents"].values()):
                raise ValueError("Cannot delete: this stockist is used by intake docs.")
            if any(int(b.get("stockist_id") or 0) == int(stockist_id) for b in self._state["sale_bills"].values()):
                raise ValueError("Cannot delete: this stockist is used by bills.")
            self._record_event("catalog_deleted", {"table_key": "stockists", "id_val": int(stockist_id)})

    def save_party(
        self, name: str, clinic_name: str = "", phone: str = "", gstin: str = "", dl_no: str = "", party_id: int | None = None
    ) -> dict[str, Any]:
        clean = re.sub(r"\s+", " ", (name or "").strip())
        if not clean:
            raise ValueError("Party name is required.")
        norm = normalize_text(clean)
        with self._lock:
            for existing in self._state["parties"].values():
                if int(existing["party_id"]) != int(party_id or 0) and existing.get("normalized_name") == norm:
                    raise ValueError(f"Party '{existing['name']}' already exists.")
            if party_id:
                cur = self._state["parties"].get(str(party_id))
                if not cur:
                    raise ValueError("Party not found.")
                rec = copy.deepcopy(cur)
                rec["name"] = clean
                rec["normalized_name"] = norm
                rec["clinic_name"] = clinic_name.strip()
                rec["phone"] = phone.strip()
                rec["gstin"] = gstin.strip().upper()
                rec["dl_no"] = dl_no.strip()
                cval = None
            else:
                new_id = int(self._state["counters"]["party_id"]) + 1
                rec = {
                    "party_id": new_id,
                    "name": clean,
                    "normalized_name": norm,
                    "clinic_name": clinic_name.strip(),
                    "phone": phone.strip(),
                    "gstin": gstin.strip().upper(),
                    "dl_no": dl_no.strip(),
                    "address": "",
                    "notes": "",
                    "created_at": utc_now_iso(),
                }
                cval = new_id
            self._record_event("catalog_saved", {"table_key": "parties", "id_col": "party_id", "record": rec, "counter_val": cval})
            return rec

    def delete_party(self, party_id: int) -> None:
        with self._lock:
            if str(party_id) not in self._state["parties"]:
                raise ValueError("Party not found.")
            if any(int(b.get("party_id") or 0) == int(party_id) for b in self._state["sale_bills"].values()):
                raise ValueError("Cannot delete: this party is used by bills.")
            self._record_event("catalog_deleted", {"table_key": "parties", "id_val": int(party_id)})

    def get_active_product_count(self) -> int:
        with self._lock:
            bal = self._lot_balances_map()
            by_prod: dict[int, float] = {}
            for lot in self._state["stock_lots"].values():
                pid = int(lot["product_id"])
                by_prod[pid] = by_prod.get(pid, 0.0) + bal.get(int(lot["lot_id"]), 0.0)
            return sum(1 for q in by_prod.values() if q > 0)

    def _find_or_prepare_entity(
        self,
        table_key: str,
        id_col: str,
        name: str,
        phone: str = "",
        extra_col: str = "",
        extra_val: str = "",
        staged_entities: list[tuple[str, str, dict[str, Any]]] | None = None,
        temp_counters: dict[str, int] | None = None,
    ) -> int:
        clean = re.sub(r"\s+", " ", (name or "").strip())
        if not clean:
            raise ValueError(f"{table_key} name cannot be empty")
        norm = normalize_text(clean)
        for existing in self._state[table_key].values():
            if existing.get("normalized_name") == norm:
                return int(existing[id_col])
        if staged_entities:
            for tk, ic, ent in staged_entities:
                if tk == table_key and ent.get("normalized_name") == norm:
                    return int(ent[ic])
        assert temp_counters is not None
        temp_counters[id_col] = int(temp_counters.get(id_col, 0)) + 1
        new_id = temp_counters[id_col]
        rec: dict[str, Any] = {
            id_col: new_id,
            "name": clean,
            "normalized_name": norm,
            "phone": phone.strip(),
            "gstin": "",
            "address": "",
            "notes": "",
            "created_at": utc_now_iso(),
        }
        if extra_col:
            rec[extra_col] = extra_val.strip()
        if staged_entities is not None:
            staged_entities.append((table_key, id_col, rec))
        return new_id

    def _find_or_prepare_product(
        self,
        name: str,
        manufacturer: str,
        hsn_code: str,
        pack_size: str,
        matched_product_id: int | None,
        staged_products: dict[int, dict[str, Any]],
        temp_counters: dict[str, int],
        company_id: int | None = None,
    ) -> int:
        clean = re.sub(r"\s+", " ", (name or "").strip())
        if not clean:
            raise ValueError("Product name cannot be empty")
        norm = normalize_text(clean)
        now = utc_now_iso()

        def _get_existing(pid: int) -> dict[str, Any] | None:
            return staged_products.get(pid) or self._state["products"].get(str(pid))

        if matched_product_id and (ex := _get_existing(int(matched_product_id))):
            prod = copy.deepcopy(ex)
            aliases = list(prod.get("aliases") or [])
            if norm != prod["normalized_name"] and clean not in aliases:
                aliases.append(clean)
                prod["aliases"] = aliases
                prod["updated_at"] = now
                staged_products[int(prod["product_id"])] = prod
            return int(prod["product_id"])

        for ex in list(self._state["products"].values()) + list(staged_products.values()):
            aliases = [normalize_text(a) for a in (ex.get("aliases") or [])]
            if ex["normalized_name"] == norm or norm in aliases:
                prod = copy.deepcopy(ex)
                changed = False
                if not prod.get("manufacturer") and manufacturer.strip():
                    prod["manufacturer"] = manufacturer.strip(); changed = True
                if not prod.get("hsn_code") and hsn_code.strip():
                    prod["hsn_code"] = hsn_code.strip(); changed = True
                if not prod.get("pack_size") and pack_size.strip():
                    prod["pack_size"] = pack_size.strip(); changed = True
                if not prod.get("company_id") and company_id:
                    prod["company_id"] = int(company_id); changed = True
                if changed:
                    prod["updated_at"] = now
                    staged_products[int(prod["product_id"])] = prod
                return int(prod["product_id"])

        temp_counters["product_id"] = int(temp_counters.get("product_id", 0)) + 1
        pid = temp_counters["product_id"]
        staged_products[pid] = {
            "product_id": pid,
            "canonical_name": clean,
            "normalized_name": norm,
            "company_id": int(company_id) if company_id else None,
            "manufacturer": manufacturer.strip(),
            "hsn_code": hsn_code.strip(),
            "pack_size": pack_size.strip(),
            "category": "",
            "aliases": [],
            "created_at": now,
            "updated_at": now,
        }
        return pid

    def check_duplicate_source_doc(self, company_name: str, bill_no: str, bill_date: str) -> list[dict[str, Any]]:
        clean_no = (bill_no or "").strip().lower()
        if not clean_no:
            return []
        cn = (company_name or "").strip().lower()
        bd = (bill_date or "").strip()
        with self._lock:
            out = []
            for sd in self._state["source_documents"].values():
                if (sd.get("bill_no") or "").strip().lower() != clean_no:
                    continue
                comp = self._state["companies"].get(str(sd.get("company_id")), {})
                cname = (comp.get("name") or sd.get("company_name_raw") or "").strip()
                if cn and cname.lower() != cn:
                    continue
                if bd and (sd.get("bill_date") or "").strip() != bd:
                    continue
                stk = self._state["stockists"].get(str(sd.get("stockist_id")), {})
                out.append(
                    {
                        "doc_id": sd["doc_id"],
                        "bill_no": sd.get("bill_no", ""),
                        "bill_date": sd.get("bill_date", ""),
                        "grand_total": sd.get("grand_total", 0),
                        "created_at": sd.get("created_at", ""),
                        "company_name": cname,
                        "stockist_name": stk.get("name") or sd.get("stockist_name_raw") or "",
                    }
                )
            out.sort(key=lambda x: x["doc_id"], reverse=True)
            return out

    def commit_intake(self, payload: dict[str, Any], images_meta: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        with self._lock:
            now = utc_now_iso()
            stockist_name = (payload.get("stockist_name") or "").strip()
            if not stockist_name:
                raise ValueError("Stockist name is required.")
            company_name = (payload.get("company_name") or "").strip()
            items = payload.get("items") or []
            if not items:
                raise ValueError("At least one item line is required.")

            tc = dict(self._state["counters"])
            staged_entities: list[tuple[str, str, dict[str, Any]]] = []
            staged_products: dict[int, dict[str, Any]] = {}

            stockist_id = self._find_or_prepare_entity("stockists", "stockist_id", stockist_name, staged_entities=staged_entities, temp_counters=tc)
            company_id = (
                self._find_or_prepare_entity("companies", "company_id", company_name, staged_entities=staged_entities, temp_counters=tc)
                if company_name
                else None
            )

            extra_fields = payload.get("extra_fields") or {}
            if isinstance(extra_fields, str):
                try:
                    extra_fields = json.loads(extra_fields)
                except Exception:
                    extra_fields = {"raw": extra_fields}

            raw_ai = payload.get("raw_ai_json") or ""
            if isinstance(raw_ai, (dict, list)):
                raw_ai = json.dumps(raw_ai, ensure_ascii=False)

            tc["doc_id"] += 1
            doc_id = tc["doc_id"]
            doc = {
                "doc_id": doc_id,
                "company_id": company_id,
                "stockist_id": stockist_id,
                "company_name_raw": company_name,
                "stockist_name_raw": stockist_name,
                "bill_no": (payload.get("bill_no") or "").strip(),
                "bill_date": (payload.get("bill_date") or date.today().isoformat()).strip(),
                "document_type": (payload.get("document_type") or "mixed").strip(),
                "entry_mode": (payload.get("entry_mode") or "MANUAL").strip().upper(),
                "ai_provider": (payload.get("ai_provider") or "").strip(),
                "ai_model": (payload.get("ai_model") or "").strip(),
                "subtotal": round_money(payload.get("subtotal")),
                "discount_total": round_money(payload.get("discount_total")),
                "tax_total": round_money(payload.get("tax_total")),
                "grand_total": round_money(payload.get("grand_total")),
                "notes": (payload.get("notes") or "").strip(),
                "raw_ai_json": raw_ai,
                "extra_fields": extra_fields,
                "created_at": now,
            }

            images_out = []
            for img in images_meta or []:
                tc["image_id"] += 1
                images_out.append(
                    {
                        "image_id": tc["image_id"],
                        "doc_id": doc_id,
                        "original_filename": img.get("original_filename", "image.jpg"),
                        "stored_rel_path": img["stored_rel_path"],
                        "content_type": img.get("content_type", "image/jpeg"),
                        "size_bytes": int(img.get("size_bytes", 0)),
                        "created_at": now,
                    }
                )

            lines_out = []
            lots_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
            movements_out = []
            created_summary = []
            computed_total = 0.0

            for item in items:
                product_name = (item.get("product_name") or "").strip()
                if not product_name:
                    raise ValueError("Every item line must have a product name.")
                qty = round_qty(item.get("qty"))
                free_qty = round_qty(item.get("free_qty"))
                if qty < 0 or free_qty < 0:
                    raise ValueError(f"Item '{product_name}' cannot have negative quantity.")
                total_units = round_qty(qty + free_qty)
                if total_units <= 0:
                    raise ValueError(f"Item '{product_name}' must have quantity > 0.")

                manufacturer = (item.get("manufacturer") or company_name).strip()
                hsn_code = (item.get("hsn_code") or "").strip()
                pack_size = (item.get("pack_size") or "").strip()
                batch_no = normalize_batch(item.get("batch_no"))
                expiry_raw = (item.get("expiry_date") or item.get("expiry_raw") or "").strip()
                expiry_norm = normalize_expiry(expiry_raw)
                purchase_rate = round_money(item.get("purchase_rate"))
                mrp = round_money(item.get("mrp"))
                sale_rate = round_money(item.get("sale_rate"))
                if purchase_rate < 0 or mrp < 0 or sale_rate < 0:
                    raise ValueError(f"Item '{product_name}' cannot have negative prices.")
                if sale_rate <= 0:
                    sale_rate = mrp if mrp > 0 else purchase_rate
                discount_pct = round_money(item.get("discount_pct"))
                gst_pct = round_money(item.get("gst_pct"))
                if discount_pct < 0 or discount_pct > 100:
                    raise ValueError(f"Item '{product_name}' discount % must be between 0 and 100.")
                if gst_pct < 0 or gst_pct > 100:
                    raise ValueError(f"Item '{product_name}' GST % must be between 0 and 100.")
                line_total = round_money(item.get("line_total"))
                if line_total < 0:
                    raise ValueError(f"Item '{product_name}' line total cannot be negative.")
                if line_total <= 0 and qty > 0 and purchase_rate > 0:
                    line_total = round_money(qty * purchase_rate * (1 - discount_pct / 100.0) * (1 + gst_pct / 100.0))
                computed_total += line_total

                item_extra = item.get("extra_fields") or {}
                if isinstance(item_extra, str):
                    try:
                        item_extra = json.loads(item_extra)
                    except Exception:
                        item_extra = {"raw": item_extra}

                product_id = self._find_or_prepare_product(
                    name=product_name,
                    manufacturer=manufacturer,
                    hsn_code=hsn_code,
                    pack_size=pack_size,
                    matched_product_id=item.get("matched_product_id"),
                    staged_products=staged_products,
                    temp_counters=tc,
                    company_id=company_id,
                )

                tc["line_id"] += 1
                line_id = tc["line_id"]
                lines_out.append(
                    {
                        "line_id": line_id,
                        "doc_id": doc_id,
                        "product_id": product_id,
                        "product_name_raw": product_name,
                        "manufacturer_raw": manufacturer,
                        "hsn_code": hsn_code,
                        "pack_size": pack_size,
                        "batch_no": batch_no,
                        "expiry_raw": expiry_raw,
                        "expiry_norm": expiry_norm,
                        "qty": qty,
                        "free_qty": free_qty,
                        "mrp": mrp,
                        "purchase_rate": purchase_rate,
                        "sale_rate": sale_rate,
                        "discount_pct": discount_pct,
                        "gst_pct": gst_pct,
                        "line_total": line_total,
                        "extra_fields": item_extra,
                        "created_at": now,
                    }
                )

                lot_key = (product_id, stockist_id, batch_no, expiry_norm, purchase_rate, mrp, doc_id)
                if lot_key in lots_by_key:
                    lot = lots_by_key[lot_key]
                    lot["initial_qty"] = round_qty(lot["initial_qty"] + qty)
                    lot["free_qty"] = round_qty(lot["free_qty"] + free_qty)
                    lot_id = int(lot["lot_id"])
                else:
                    tc["lot_id"] += 1
                    lot_id = tc["lot_id"]
                    lots_by_key[lot_key] = {
                        "lot_id": lot_id,
                        "product_id": product_id,
                        "stockist_id": stockist_id,
                        "company_id": company_id,
                        "source_doc_id": doc_id,
                        "source_line_id": line_id,
                        "batch_no": batch_no,
                        "expiry_raw": expiry_raw,
                        "expiry_norm": expiry_norm,
                        "purchase_rate": purchase_rate,
                        "mrp": mrp,
                        "sale_rate": sale_rate,
                        "discount_pct": discount_pct,
                        "gst_pct": gst_pct,
                        "pack_size": pack_size,
                        "hsn_code": hsn_code,
                        "initial_qty": qty,
                        "free_qty": free_qty,
                        "extra_fields": item_extra,
                        "created_at": now,
                    }

                tc["movement_id"] += 1
                movements_out.append(
                    {
                        "movement_id": tc["movement_id"],
                        "lot_id": lot_id,
                        "movement_type": "IN",
                        "qty_delta": total_units,
                        "source_doc_id": doc_id,
                        "sale_bill_id": None,
                        "reason": f"Intake #{doc_id} ({doc['entry_mode']})",
                        "created_at": now,
                    }
                )
                created_summary.append(
                    {
                        "lot_id": lot_id,
                        "product_id": product_id,
                        "product_name": product_name,
                        "batch_no": batch_no,
                        "expiry_norm": expiry_norm,
                        "qty_added": total_units,
                    }
                )

            if doc["grand_total"] <= 0 and computed_total > 0:
                doc["grand_total"] = round_money(computed_total)
                if doc["subtotal"] <= 0:
                    doc["subtotal"] = round_money(computed_total)

            self._record_event(
                "intake_committed",
                {
                    "new_entities": staged_entities,
                    "new_or_updated_products": list(staged_products.values()),
                    "doc": doc,
                    "images": images_out,
                    "lines": lines_out,
                    "lots": list(lots_by_key.values()),
                    "movements": movements_out,
                    "counters": tc,
                },
                sync_immediately=not bool(images_meta),
            )

        for img in images_meta or []:
            rel = img["stored_rel_path"].replace("\\", "/")
            local_p = self.uploads_dir / rel
            remote_folder = f"{DRIVE_PHOTOS_DIR}/{rel.rsplit('/', 1)[0]}" if "/" in rel else DRIVE_PHOTOS_DIR
            remote_name = rel.rsplit("/", 1)[-1]
            self.queue_file_upload(local_p, remote_folder, remote_name, img.get("content_type", "image/jpeg"), overwrite=False)
            if img.get("staging_token"):
                self.queue_staging_delete(img["staging_token"])
        self.flush_if_write_through()

        return {
            "doc_id": doc_id,
            "stockist_id": stockist_id,
            "company_id": company_id,
            "lots_created": len(created_summary),
            "items": created_summary,
        }

    def list_source_documents(self) -> list[dict[str, Any]]:
        with self._lock:
            s = self._state
            item_counts: dict[int, int] = {}
            for li in s["source_document_items"].values():
                item_counts[int(li["doc_id"])] = item_counts.get(int(li["doc_id"]), 0) + 1
            img_counts: dict[int, int] = {}
            for im in s["source_document_images"].values():
                img_counts[int(im["doc_id"])] = img_counts.get(int(im["doc_id"]), 0) + 1
            docs = []
            for sd in s["source_documents"].values():
                did = int(sd["doc_id"])
                comp = s["companies"].get(str(sd.get("company_id")), {})
                stk = s["stockists"].get(str(sd.get("stockist_id")), {})
                docs.append(
                    {
                        "doc_id": did,
                        "bill_no": sd.get("bill_no", ""),
                        "bill_date": sd.get("bill_date", ""),
                        "document_type": sd.get("document_type", ""),
                        "entry_mode": sd.get("entry_mode", "MANUAL"),
                        "ai_provider": sd.get("ai_provider", ""),
                        "ai_model": sd.get("ai_model", ""),
                        "grand_total": sd.get("grand_total", 0),
                        "created_at": sd.get("created_at", ""),
                        "company_name": comp.get("name") or sd.get("company_name_raw") or "",
                        "stockist_name": stk.get("name") or sd.get("stockist_name_raw") or "",
                        "item_count": item_counts.get(did, 0),
                        "image_count": img_counts.get(did, 0),
                    }
                )
            docs.sort(key=lambda x: x["doc_id"], reverse=True)
            return docs

    def get_source_document(self, doc_id: int) -> dict[str, Any] | None:
        with self._lock:
            s = self._state
            sd = s["source_documents"].get(str(doc_id))
            if not sd:
                return None
            out = copy.deepcopy(sd)
            comp = s["companies"].get(str(sd.get("company_id")), {})
            stk = s["stockists"].get(str(sd.get("stockist_id")), {})
            out["company_name"] = comp.get("name") or sd.get("company_name_raw") or ""
            out["stockist_name"] = stk.get("name") or sd.get("stockist_name_raw") or ""
            out["items"] = sorted(
                [copy.deepcopy(li) for li in s["source_document_items"].values() if int(li["doc_id"]) == doc_id],
                key=lambda x: x["line_id"],
            )
            out["images"] = sorted(
                [copy.deepcopy(im) for im in s["source_document_images"].values() if int(im["doc_id"]) == doc_id],
                key=lambda x: x["image_id"],
            )
            return out

    def list_grouped_inventory(
        self,
        stockist_id: int | None = None,
        search: str = "",
        include_zero: bool = False,
        exclude_expired: bool = False,
    ) -> list[dict[str, Any]]:
        with self._lock:
            s = self._state
            bal = self._lot_balances_map()
            img_counts: dict[int, int] = {}
            for im in s["source_document_images"].values():
                img_counts[int(im["doc_id"])] = img_counts.get(int(im["doc_id"]), 0) + 1
            q = search.strip().lower()

            grouped: dict[int, dict[str, Any]] = {}
            sorted_lots = sorted(
                s["stock_lots"].values(),
                key=lambda l: (
                    (s["products"].get(str(l["product_id"]), {}).get("canonical_name") or "").lower(),
                    l["expiry_norm"] or "9999-99",
                    float(l["purchase_rate"] or 0),
                    int(l["lot_id"]),
                ),
            )
            for l in sorted_lots:
                if stockist_id and int(l["stockist_id"]) != int(stockist_id):
                    continue
                avail = bal.get(int(l["lot_id"]), 0.0)
                if not include_zero and avail <= 0:
                    continue
                exp_stat = expiry_status(l.get("expiry_norm", ""))
                is_exp = exp_stat == "EXPIRED"
                if exclude_expired and is_exp:
                    continue
                prod = s["products"].get(str(l["product_id"]), {})
                stk = s["stockists"].get(str(l["stockist_id"]), {})
                sd = s["source_documents"].get(str(l["source_doc_id"]), {})
                comp = s["companies"].get(str(l.get("company_id")), {})
                cname = comp.get("name") or sd.get("company_name_raw") or ""
                if q:
                    haystack = " ".join(
                        [prod.get("canonical_name", ""), prod.get("manufacturer", ""), l.get("batch_no", ""), sd.get("bill_no", ""), cname, stk.get("name", "")]
                    ).lower()
                    if q not in haystack:
                        continue

                pid = int(l["product_id"])
                if pid not in grouped:
                    grouped[pid] = {
                        "product_id": pid,
                        "canonical_name": prod.get("canonical_name", ""),
                        "manufacturer": prod.get("manufacturer", ""),
                        "hsn_code": l.get("hsn_code") or prod.get("hsn_code", ""),
                        "pack_size": l.get("pack_size") or prod.get("pack_size", ""),
                        "category": prod.get("category", ""),
                        "total_available_qty": 0.0,
                        "sellable_qty": 0.0,
                        "expired_qty": 0.0,
                        "variant_count": 0,
                        "total_stock_value": 0.0,
                        "sellable_stock_value": 0.0,
                        "expired_stock_value": 0.0,
                        "lots": [],
                    }
                lot_val = round_money(avail * float(l.get("purchase_rate") or 0))
                grouped[pid]["total_available_qty"] = round_qty(grouped[pid]["total_available_qty"] + avail)
                grouped[pid]["variant_count"] += 1
                grouped[pid]["total_stock_value"] = round_money(grouped[pid]["total_stock_value"] + lot_val)
                if is_exp:
                    grouped[pid]["expired_qty"] = round_qty(grouped[pid]["expired_qty"] + avail)
                    grouped[pid]["expired_stock_value"] = round_money(grouped[pid]["expired_stock_value"] + lot_val)
                else:
                    grouped[pid]["sellable_qty"] = round_qty(grouped[pid]["sellable_qty"] + avail)
                    grouped[pid]["sellable_stock_value"] = round_money(grouped[pid]["sellable_stock_value"] + lot_val)
                grouped[pid]["lots"].append(
                    {
                        "lot_id": int(l["lot_id"]),
                        "product_id": pid,
                        "stockist_id": int(l["stockist_id"]),
                        "stockist_name": stk.get("name", ""),
                        "company_name": cname,
                        "source_doc_id": int(l["source_doc_id"]),
                        "source_bill_no": sd.get("bill_no", ""),
                        "source_bill_date": sd.get("bill_date", ""),
                        "source_entry_mode": sd.get("entry_mode", "MANUAL"),
                        "source_document_type": sd.get("document_type", ""),
                        "image_count": img_counts.get(int(l["source_doc_id"]), 0),
                        "batch_no": l.get("batch_no", ""),
                        "expiry_raw": l.get("expiry_raw", ""),
                        "expiry_norm": l.get("expiry_norm", ""),
                        "expiry_status": exp_stat,
                        "purchase_rate": round_money(l.get("purchase_rate")),
                        "mrp": round_money(l.get("mrp")),
                        "sale_rate": round_money(l.get("sale_rate")),
                        "discount_pct": round_money(l.get("discount_pct")),
                        "gst_pct": round_money(l.get("gst_pct")),
                        "pack_size": l.get("pack_size", ""),
                        "hsn_code": l.get("hsn_code", ""),
                        "rack_location": l.get("rack_location", ""),
                        "mfg_date": l.get("mfg_date", ""),
                        "initial_qty": round_qty(l.get("initial_qty")),
                        "free_qty": round_qty(l.get("free_qty")),
                        "available_qty": avail,
                        "stock_value": lot_val,
                        "is_disposed": bool(l.get("is_disposed", False)) and avail <= 0,
                        "disposal_reason_code": l.get("disposal_reason_code", ""),
                        "extra_fields": copy.deepcopy(l.get("extra_fields") or {}),
                        "created_at": l.get("created_at", ""),
                    }
                )
            return list(grouped.values())

    def get_lot_trace(self, lot_id: int) -> dict[str, Any] | None:
        with self._lock:
            s = self._state
            lot = s["stock_lots"].get(str(lot_id))
            if not lot:
                return None
            prod = s["products"].get(str(lot["product_id"]), {})
            stk = s["stockists"].get(str(lot["stockist_id"]), {})
            sd = s["source_documents"].get(str(lot["source_doc_id"]), {})
            comp = s["companies"].get(str(lot.get("company_id")), {})
            images = sorted(
                [copy.deepcopy(im) for im in s["source_document_images"].values() if int(im["doc_id"]) == int(lot["source_doc_id"])],
                key=lambda x: x["image_id"],
            )
            movements = []
            for m in s["stock_movements"]:
                if int(m["lot_id"]) == lot_id:
                    mc = copy.deepcopy(m)
                    sb = s["sale_bills"].get(str(m.get("sale_bill_id")), {}) if m.get("sale_bill_id") else {}
                    pty = s["parties"].get(str(sb.get("party_id")), {}) if sb else {}
                    mc["sale_bill_number"] = sb.get("bill_number")
                    mc["party_name"] = pty.get("name")
                    movements.append(mc)
            sales = []
            for si in s["sale_bill_items"].values():
                if int(si["lot_id"]) == lot_id:
                    sb = s["sale_bills"].get(str(si["bill_id"]), {})
                    pty = s["parties"].get(str(sb.get("party_id")), {})
                    sales.append(
                        {
                            "bill_id": sb.get("bill_id"),
                            "bill_number": sb.get("bill_number"),
                            "bill_date": sb.get("bill_date"),
                            "payment_status": sb.get("payment_status"),
                            "is_void": sb.get("is_void", 0),
                            "party_name": pty.get("name", ""),
                            "qty": si.get("qty", 0),
                            "bonus_pct": si.get("bonus_pct", 0),
                            "ptr": si.get("ptr", si.get("rate", 0)),
                            "mrp_snapshot": si.get("mrp_snapshot", 0),
                            "line_total": si.get("line_total", 0),
                        }
                    )
            sales.sort(key=lambda x: x["bill_id"] or 0, reverse=True)
            return {
                "lot": {
                    "lot_id": int(lot["lot_id"]),
                    "product_id": int(lot["product_id"]),
                    "product_name": prod.get("canonical_name", ""),
                    "manufacturer": prod.get("manufacturer", ""),
                    "stockist_name": stk.get("name", ""),
                    "batch_no": lot.get("batch_no", ""),
                    "expiry_raw": lot.get("expiry_raw", ""),
                    "expiry_norm": lot.get("expiry_norm", ""),
                    "expiry_status": expiry_status(lot.get("expiry_norm", "")),
                    "purchase_rate": round_money(lot.get("purchase_rate")),
                    "mrp": round_money(lot.get("mrp")),
                    "sale_rate": round_money(lot.get("sale_rate")),
                    "discount_pct": round_money(lot.get("discount_pct")),
                    "gst_pct": round_money(lot.get("gst_pct")),
                    "pack_size": lot.get("pack_size", ""),
                    "hsn_code": lot.get("hsn_code", ""),
                    "initial_qty": round_qty(lot.get("initial_qty")),
                    "free_qty": round_qty(lot.get("free_qty")),
                    "available_qty": self._lot_available(lot_id),
                    "extra_fields": copy.deepcopy(lot.get("extra_fields") or {}),
                    "modification_log": copy.deepcopy(lot.get("modification_log") or []),
                },
                "origin_document": {
                    "doc_id": int(lot["source_doc_id"]),
                    "company_name": comp.get("name") or sd.get("company_name_raw") or "",
                    "stockist_name": stk.get("name", ""),
                    "bill_no": sd.get("bill_no", ""),
                    "bill_date": sd.get("bill_date", ""),
                    "document_type": sd.get("document_type", ""),
                    "entry_mode": sd.get("entry_mode", "MANUAL"),
                    "ai_provider": sd.get("ai_provider", ""),
                    "ai_model": sd.get("ai_model", ""),
                    "grand_total": round_money(sd.get("grand_total")),
                    "notes": sd.get("notes", ""),
                    "extra_fields": copy.deepcopy(sd.get("extra_fields") or {}),
                    "created_at": sd.get("created_at", ""),
                    "images": images,
                },
                "forward_sales": sales,
                "movements": movements,
            }

    def adjust_lot_stock(self, lot_id: int, qty_delta: float, reason: str) -> dict[str, Any]:
        delta = round_qty(qty_delta)
        if delta == 0:
            raise ValueError("Adjustment quantity cannot be zero.")
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise ValueError("A reason is required for stock adjustments.")
        with self._lock:
            if str(lot_id) not in self._state["stock_lots"]:
                raise ValueError("Stock lot not found.")
            avail = self._lot_available(lot_id)
            new_avail = round_qty(avail + delta)
            if new_avail < 0:
                raise ValueError(f"Cannot reduce stock below 0 (current available: {avail}).")
            mv_id = int(self._state["counters"]["movement_id"]) + 1
            mv = {
                "movement_id": mv_id,
                "lot_id": lot_id,
                "movement_type": "ADJUST",
                "qty_delta": delta,
                "source_doc_id": None,
                "sale_bill_id": None,
                "reason": clean_reason,
                "created_at": utc_now_iso(),
            }
            self._record_event("stock_adjusted", {"movement": mv})
            return {"lot_id": lot_id, "available_qty": new_avail, "qty_delta": delta}

    def modify_lot(self, lot_id: int, payload: dict[str, Any], actor: str = "Owner") -> dict[str, Any]:
        with self._lock:
            existing = self._state["stock_lots"].get(str(lot_id))
            if not existing:
                raise ValueError("Stock lot not found.")

            lot = copy.deepcopy(existing)
            cur_prod = self._state["products"].get(str(lot["product_id"]), {})
            cur_stk = self._state["stockists"].get(str(lot["stockist_id"]), {})
            cur_comp = self._state["companies"].get(str(lot.get("company_id")), {})
            cur_avail = self._lot_available(lot_id)

            tc = {k: int(v) for k, v in self._state["counters"].items()}
            new_entities: list[tuple[str, str, dict[str, Any]]] = []
            staged_products: dict[int, dict[str, Any]] = {}
            changes: list[str] = []

            if "product_name" in payload and payload["product_name"] is not None:
                pname = str(payload["product_name"]).strip()
                if not pname:
                    raise ValueError("Product name cannot be empty.")
                if normalize_text(pname) != normalize_text(cur_prod.get("canonical_name", "")):
                    new_pid = self._find_or_prepare_product(
                        name=pname,
                        manufacturer=(payload.get("company_name") or cur_comp.get("name") or "").strip(),
                        hsn_code=str(payload.get("hsn_code") if payload.get("hsn_code") is not None else lot.get("hsn_code", "")).strip(),
                        pack_size=str(payload.get("pack_size") if payload.get("pack_size") is not None else lot.get("pack_size", "")).strip(),
                        matched_product_id=None,
                        staged_products=staged_products,
                        temp_counters=tc,
                    )
                    lot["product_id"] = new_pid
                    changes.append(f"Product: {cur_prod.get('canonical_name', '')} -> {pname}")

            if "stockist_name" in payload and payload["stockist_name"] is not None:
                sname = str(payload["stockist_name"]).strip()
                if not sname:
                    raise ValueError("Stockist name cannot be empty.")
                if normalize_text(sname) != normalize_text(cur_stk.get("name", "")):
                    lot["stockist_id"] = self._find_or_prepare_entity(
                        "stockists", "stockist_id", sname,
                        staged_entities=new_entities, temp_counters=tc,
                    )
                    changes.append(f"Stockist: {cur_stk.get('name', '')} -> {sname}")

            if "company_name" in payload and payload["company_name"] is not None:
                cname = str(payload["company_name"]).strip()
                if normalize_text(cname) != normalize_text(cur_comp.get("name", "")):
                    lot["company_id"] = (
                        self._find_or_prepare_entity(
                            "companies", "company_id", cname,
                            staged_entities=new_entities, temp_counters=tc,
                        )
                        if cname
                        else None
                    )
                    changes.append(f"Company: {cur_comp.get('name', '-') or '-'} -> {cname or '-'}")

            if "batch_no" in payload and payload["batch_no"] is not None:
                new_batch = normalize_batch(str(payload["batch_no"]))
                if new_batch != lot.get("batch_no", ""):
                    changes.append(f"Batch: {lot.get('batch_no') or '-'} -> {new_batch or '-'}")
                    lot["batch_no"] = new_batch

            if "expiry_date" in payload and payload["expiry_date"] is not None:
                new_raw = str(payload["expiry_date"]).strip()
                new_norm = normalize_expiry(new_raw)
                if new_norm != lot.get("expiry_norm", ""):
                    changes.append(f"Expiry: {lot.get('expiry_norm') or '-'} -> {new_norm or '-'}")
                lot["expiry_raw"] = new_raw
                lot["expiry_norm"] = new_norm

            money_fields = [
                ("purchase_rate", "Buy Rate"),
                ("mrp", "MRP"),
                ("sale_rate", "PTR"),
                ("discount_pct", "Disc %"),
                ("gst_pct", "GST %"),
            ]
            for key, label in money_fields:
                if key in payload and payload[key] is not None:
                    new_val = round_money(payload[key])
                    if new_val < 0:
                        raise ValueError(f"{label} cannot be negative.")
                    if key == "discount_pct" and new_val > 100:
                        raise ValueError("Disc % cannot exceed 100.")
                    old_val = round_money(lot.get(key))
                    if new_val != old_val:
                        changes.append(f"{label}: {old_val:.2f} -> {new_val:.2f}")
                        lot[key] = new_val

            for key, label in [("hsn_code", "HSN"), ("pack_size", "Pack"), ("rack_location", "Rack"), ("mfg_date", "Mfg Date")]:
                if key in payload and payload[key] is not None:
                    new_s = str(payload[key]).strip()
                    if new_s != (lot.get(key) or ""):
                        changes.append(f"{label}: {lot.get(key) or '-'} -> {new_s or '-'}")
                        lot[key] = new_s

            mv = None
            new_avail = cur_avail
            if "available_qty" in payload and payload["available_qty"] is not None:
                new_avail = round_qty(payload["available_qty"])
                if new_avail < 0:
                    raise ValueError("Available quantity cannot be negative.")
                delta = round_qty(new_avail - cur_avail)
                if delta != 0:
                    tc["movement_id"] += 1
                    note = str(payload.get("reason") or "").strip()
                    mv = {
                        "movement_id": tc["movement_id"],
                        "lot_id": lot_id,
                        "movement_type": "EDIT",
                        "qty_delta": delta,
                        "source_doc_id": None,
                        "sale_bill_id": None,
                        "reason": note or f"Edited qty ({cur_avail} -> {new_avail})",
                        "created_at": utc_now_iso(),
                    }
                    changes.append(f"Qty: {cur_avail} -> {new_avail}")

            if not changes:
                return {"lot_id": lot_id, "available_qty": cur_avail, "changes": []}

            mod_log = list(lot.get("modification_log") or [])
            mod_log.append(
                {
                    "edited_at": utc_now_iso(),
                    "edited_by": actor,
                    "reason": str(payload.get("reason") or "").strip(),
                    "changes": changes,
                }
            )
            lot["modification_log"] = mod_log

            self._record_event(
                "lot_modified",
                {
                    "new_entities": new_entities,
                    "new_or_updated_products": list(staged_products.values()),
                    "lot": lot,
                    "movement": mv,
                    "counters": {
                        "product_id": tc["product_id"],
                        "company_id": tc["company_id"],
                        "stockist_id": tc["stockist_id"],
                        "movement_id": tc["movement_id"],
                    },
                },
            )
            return {"lot_id": lot_id, "available_qty": new_avail, "changes": changes}

    def write_off_lot(
        self,
        lot_id: int,
        qty: float | None,
        reason_code: str,
        reason: str,
        actor: str = "Owner",
    ) -> dict[str, Any]:
        """Soft write-off / disposal of exact lot stock with immutable audit trail (never hard-deletes)."""
        code = (reason_code or "").strip().upper()
        if code not in WRITE_OFF_REASONS:
            raise ValueError(f"Invalid write-off reason code. Use one of: {', '.join(sorted(WRITE_OFF_REASONS))}.")
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise ValueError("A reason note is required to remove or write off stock.")
        with self._lock:
            existing = self._state["stock_lots"].get(str(lot_id))
            if not existing:
                raise ValueError("Stock lot not found.")
            avail = self._lot_available(lot_id)
            if avail <= 0:
                raise ValueError("This lot already has 0 available stock.")
            remove_qty = avail if qty is None else round_qty(qty)
            if remove_qty <= 0:
                raise ValueError("Quantity to write off must be greater than zero.")
            if remove_qty > avail:
                raise ValueError(f"Cannot write off {remove_qty}; only {avail} available on this lot.")

            unit_cost = round_money(existing.get("purchase_rate"))
            loss_val = round_money(remove_qty * unit_cost)
            new_avail = round_qty(avail - remove_qty)
            now = utc_now_iso()

            tc = {k: int(v) for k, v in self._state["counters"].items()}
            tc["movement_id"] += 1
            mv = {
                "movement_id": tc["movement_id"],
                "lot_id": lot_id,
                "movement_type": "WRITE_OFF",
                "qty_delta": -remove_qty,
                "source_doc_id": None,
                "sale_bill_id": None,
                "reason_code": code,
                "reason": f"[{code}] {clean_reason}",
                "unit_cost": unit_cost,
                "loss_value": loss_val,
                "recorded_by": actor,
                "created_at": now,
            }

            lot = copy.deepcopy(existing)
            if new_avail <= 0:
                lot["is_disposed"] = True
                lot["disposal_reason_code"] = code
                lot["disposed_at"] = now
            mod_log = list(lot.get("modification_log") or [])
            mod_log.append(
                {
                    "edited_at": now,
                    "edited_by": actor,
                    "reason": f"[{code}] {clean_reason}",
                    "changes": [
                        f"Write-off ({code}): {remove_qty} units removed (Qty {avail} -> {new_avail}, Loss Rs.{loss_val:,.2f})"
                    ],
                }
            )
            lot["modification_log"] = mod_log

            self._record_event(
                "lot_modified",
                {
                    "new_entities": [],
                    "new_or_updated_products": [],
                    "lot": lot,
                    "movement": mv,
                    "counters": {"movement_id": tc["movement_id"]},
                },
            )
            return {
                "lot_id": lot_id,
                "removed_qty": remove_qty,
                "available_qty": new_avail,
                "reason_code": code,
                "loss_value": loss_val,
                "is_disposed": new_avail <= 0,
            }

    # ---------- Bills: Create / Modify / Installment Payments / Void ----------

    def _validate_bill_items(
        self,
        items: list[dict[str, Any]],
        stockist_id: int,
        available_map: dict[int, float],
        tc: dict[str, int],
        allow_expired_lot_ids: set[int] | None = None,
        expiry_as_of: date | None = None,
    ) -> tuple[list[dict[str, Any]], float, float, float, float, float]:
        if not items:
            raise ValueError("Add at least one item to the Estimated Bill.")
        validated = []
        subtotal = bonus_total = discount_total = tax_total = 0.0
        for it in items:
            lot_id = int(it["lot_id"])
            qty = round_qty(it.get("qty"))
            if qty <= 0:
                raise ValueError("Sale quantity must be greater than zero.")
            lot = self._state["stock_lots"].get(str(lot_id))
            if not lot:
                raise ValueError(f"Stock lot #{lot_id} not found.")
            prod = self._state["products"].get(str(lot["product_id"]), {})
            if int(lot["stockist_id"]) != stockist_id:
                raise ValueError(f"Lot #{lot_id} ({prod.get('canonical_name', '')}) does not belong to selected stockist.")
            if expiry_status(lot.get("expiry_norm", ""), as_of=expiry_as_of) == "EXPIRED":
                if not (allow_expired_lot_ids and lot_id in allow_expired_lot_ids):
                    raise ValueError(
                        f"Cannot sell expired batch: {prod.get('canonical_name', '')} (Batch {lot.get('batch_no') or '-'}, Exp {lot.get('expiry_norm')}). Write it off from Stock instead."
                    )
            avail = available_map.get(lot_id, 0.0)
            if qty > avail:
                raise ValueError(
                    f"Insufficient stock for {prod.get('canonical_name', '')} (Batch {lot.get('batch_no') or '-'}): available {avail}, requested {qty}."
                )
            available_map[lot_id] = round_qty(avail - qty)

            ptr_in = it.get("ptr") if it.get("ptr") is not None else it.get("rate")
            ptr = round_money(ptr_in, default=float(lot.get("sale_rate") or lot.get("mrp") or lot.get("purchase_rate") or 0))
            mrp_in = it.get("mrp") if it.get("mrp") is not None else it.get("mrp_snapshot")
            mrp_snap = round_money(mrp_in, default=float(lot.get("mrp") or 0))
            if ptr < 0 or mrp_snap < 0:
                raise ValueError("MRP and PTR cannot be negative.")
            if mrp_snap > 0 and ptr > mrp_snap + 0.005:
                raise ValueError(
                    f"DPCO rule: PTR (Rs.{ptr:.2f}) cannot exceed MRP (Rs.{mrp_snap:.2f}) for {prod.get('canonical_name', '')}."
                )
            bonus_pct = round_money(it.get("bonus_pct"))
            disc_pct = round_money(it.get("discount_pct"))
            gst_pct = round_money(it.get("gst_pct"))
            if bonus_pct < 0 or bonus_pct > 100:
                raise ValueError("Bonus % must be between 0 and 100.")
            if disc_pct < 0 or disc_pct > 100:
                raise ValueError("Discount % must be between 0 and 100.")
            if gst_pct < 0 or gst_pct > 100:
                raise ValueError("GST % must be between 0 and 100.")

            calc = calc_bill_line_amounts(qty, ptr, bonus_pct, disc_pct, gst_pct)
            subtotal += calc["gross"]
            bonus_total += calc["bonus_amount"]
            discount_total += calc["discount_amount"]
            tax_total += calc["tax_amount"]

            tc["sale_item_id"] += 1
            validated.append(
                {
                    "sale_item_id": tc["sale_item_id"],
                    "lot_id": lot_id,
                    "product_id": int(lot["product_id"]),
                    "product_name_snapshot": prod.get("canonical_name", ""),
                    "hsn_snapshot": lot.get("hsn_code") or prod.get("hsn_code", ""),
                    "pack_snapshot": lot.get("pack_size") or prod.get("pack_size", ""),
                    "batch_no_snapshot": lot.get("batch_no", ""),
                    "expiry_snapshot": lot.get("expiry_norm") or lot.get("expiry_raw") or "",
                    "mrp_snapshot": mrp_snap,
                    "qty": qty,
                    "bonus_pct": bonus_pct,
                    "bonus_amount": calc["bonus_amount"],
                    "ptr": ptr,
                    "discount_pct": disc_pct,
                    "gst_pct": gst_pct,
                    "line_total": calc["line_total"],
                }
            )
        net_total = round_money(subtotal - bonus_total - discount_total + tax_total)
        return validated, round_money(subtotal), round_money(bonus_total), round_money(discount_total), round_money(tax_total), net_total

    def create_sale_bill(self, payload: dict[str, Any], actor: str = "Owner") -> dict[str, Any]:
        with self._lock:
            now = utc_now_iso()
            tc = dict(self._state["counters"])
            staged_entities: list[tuple[str, str, dict[str, Any]]] = []

            stockist_id = payload.get("stockist_id")
            stockist_name = (payload.get("stockist_name") or "").strip()
            if not stockist_id and stockist_name:
                stockist_id = self._find_or_prepare_entity("stockists", "stockist_id", stockist_name, staged_entities=staged_entities, temp_counters=tc)
            if not stockist_id:
                raise ValueError("Stockist is required.")
            stockist_id = int(stockist_id)
            if str(stockist_id) not in self._state["stockists"] and not any(
                tk == "stockists" and int(ent["stockist_id"]) == stockist_id for tk, _, ent in staged_entities
            ):
                raise ValueError("Selected stockist not found.")

            party_id = payload.get("party_id")
            party_name = (payload.get("party_name") or "").strip()
            if not party_id and party_name:
                party_id = self._find_or_prepare_entity(
                    "parties", "party_id", party_name,
                    phone=payload.get("party_phone") or "",
                    extra_col="clinic_name",
                    extra_val=payload.get("party_clinic") or "",
                    staged_entities=staged_entities,
                    temp_counters=tc,
                )
            if not party_id:
                raise ValueError("Party name is required.")
            party_id = int(party_id)
            if str(party_id) not in self._state["parties"] and not any(
                tk == "parties" and int(ent["party_id"]) == party_id for tk, _, ent in staged_entities
            ):
                raise ValueError("Selected party not found.")

            bal = self._lot_balances_map()
            validated_lines, subtotal, bonus_total, discount_total, tax_total, net_total = self._validate_bill_items(
                payload.get("items") or [], stockist_id, bal, tc
            )

            bill_date_str = (payload.get("bill_date") or date.today().isoformat()).strip()
            tc["bill_id"] += 1
            bill_id = tc["bill_id"]
            tc["bill_number"] += 1
            bill_number = f"EB-{date.today().year}-{tc['bill_number']:04d}"

            pty_obj = self._state["parties"].get(str(party_id)) or next(
                (ent for tk, _, ent in staged_entities if tk == "parties" and int(ent["party_id"]) == party_id), {}
            )
            month_folder = bill_date_str[:7] if re.match(r"^\d{4}-\d{2}", bill_date_str) else date.today().strftime("%Y-%m")
            pdf_rel_path = f"{month_folder}/{bill_number}_{slugify_name(pty_obj.get('name', 'Party'))}.pdf"

            payments = []
            raw_paid = round_money(payload.get("amount_paid"))
            if raw_paid < 0:
                raise ValueError("Initial payment cannot be negative.")
            initial_paid = raw_paid
            if initial_paid > 0:
                tc["payment_id"] = int(tc.get("payment_id", 0)) + 1
                payments.append(
                    {
                        "payment_id": tc["payment_id"],
                        "date": bill_date_str,
                        "amount": initial_paid,
                        "method": (payload.get("payment_method") or "Cash").strip(),
                        "reference": (payload.get("payment_reference") or "").strip(),
                        "note": "Initial payment on bill creation",
                        "recorded_by": actor,
                        "is_reversal": False,
                        "reverses_payment_id": None,
                        "created_at": now,
                    }
                )

            bill: dict[str, Any] = {
                "bill_id": bill_id,
                "bill_number": bill_number,
                "bill_title": "ESTIMATED BILL",
                "stockist_id": stockist_id,
                "party_id": party_id,
                "bill_date": bill_date_str,
                "tax_mode": "INTER" if str(payload.get("tax_mode") or "").upper() == "INTER" else "INTRA",
                "subtotal": subtotal,
                "bonus_total": bonus_total,
                "discount_total": discount_total,
                "tax_total": tax_total,
                "net_total": net_total,
                "credit_total": 0.0,
                "credit_notes": [],
                "amount_paid": 0.0,
                "payment_status": "UNPAID",
                "payments": payments,
                "revision_no": 1,
                "modification_log": [],
                "notes": (payload.get("notes") or "").strip(),
                "is_void": 0,
                "void_reason": "",
                "pdf_rel_path": pdf_rel_path,
                "created_by": actor,
                "created_at": now,
                "updated_at": now,
            }
            _recompute_payment_totals(bill)

            movements_out = []
            for line in validated_lines:
                line["bill_id"] = bill_id
                tc["movement_id"] += 1
                movements_out.append(
                    {
                        "movement_id": tc["movement_id"],
                        "lot_id": line["lot_id"],
                        "movement_type": "OUT",
                        "qty_delta": -line["qty"],
                        "source_doc_id": None,
                        "sale_bill_id": bill_id,
                        "reason": f"Sold on {bill_number}",
                        "created_at": now,
                    }
                )

            self._record_event(
                "sale_created",
                {"new_entities": staged_entities, "bill": bill, "items": validated_lines, "movements": movements_out, "counters": tc},
                sync_immediately=False,
            )
            return self.get_sale_bill(bill_id)

    def modify_sale_bill(self, bill_id: int, payload: dict[str, Any], actor: str = "Owner") -> dict[str, Any]:
        """Modify an existing non-voided Estimated Bill, reconciling stock deltas & recording full diff log."""
        reason = (payload.get("reason") or "").strip()
        if not reason:
            raise ValueError("Modification reason is required.")
        with self._lock:
            old_bill = self._state["sale_bills"].get(str(bill_id))
            if not old_bill:
                raise ValueError("Estimated Bill not found.")
            if old_bill.get("is_void"):
                raise ValueError("Cannot modify a voided bill.")
            if old_bill.get("credit_notes"):
                raise ValueError("Cannot edit a bill that already has Credit Notes. Issue another Credit Note instead.")

            now = utc_now_iso()
            tc = dict(self._state["counters"])
            staged_entities: list[tuple[str, str, dict[str, Any]]] = []
            stockist_id = int(old_bill["stockist_id"])

            old_items = sorted(
                [copy.deepcopy(si) for si in self._state["sale_bill_items"].values() if int(si["bill_id"]) == bill_id],
                key=lambda x: x["sale_item_id"],
            )
            # Virtual available stock after returning old_items quantities
            bal = self._lot_balances_map()
            for oi in old_items:
                lid = int(oi["lot_id"])
                bal[lid] = round_qty(bal.get(lid, 0.0) + float(oi["qty"]))

            existing_lot_ids = {int(oi["lot_id"]) for oi in old_items}
            try:
                old_bill_date = date.fromisoformat((old_bill.get("bill_date") or "")[:10])
            except ValueError:
                old_bill_date = None
            new_items, subtotal, bonus_total, discount_total, tax_total, net_total = self._validate_bill_items(
                payload.get("items") or [],
                stockist_id,
                bal,
                tc,
                allow_expired_lot_ids=existing_lot_ids,
                expiry_as_of=old_bill_date,
            )
            for ni in new_items:
                ni["bill_id"] = bill_id

            # Resolve Party (can be updated)
            party_name = (payload.get("party_name") or "").strip()
            old_party_obj = self._state["parties"].get(str(old_bill["party_id"]), {})
            if party_name:
                new_party_id = self._find_or_prepare_entity(
                    "parties", "party_id", party_name,
                    phone=payload.get("party_phone") or "",
                    extra_col="clinic_name",
                    extra_val=payload.get("party_clinic") or "",
                    staged_entities=staged_entities,
                    temp_counters=tc,
                )
            else:
                new_party_id = int(old_bill["party_id"])
            new_party_obj = self._state["parties"].get(str(new_party_id)) or next(
                (ent for tk, _, ent in staged_entities if tk == "parties" and int(ent["party_id"]) == new_party_id), old_party_obj
            )

            new_date = (payload.get("bill_date") or old_bill["bill_date"]).strip()
            new_notes = (payload.get("notes") if payload.get("notes") is not None else old_bill.get("notes", "")).strip()

            # Build human-readable diff log
            changes: list[str] = []
            if old_party_obj.get("name") != new_party_obj.get("name"):
                changes.append(f"Party: {old_party_obj.get('name', '-')} -> {new_party_obj.get('name', '-')}")
            if old_bill.get("bill_date") != new_date:
                changes.append(f"Date: {old_bill.get('bill_date')} -> {new_date}")
            if (old_bill.get("notes") or "") != new_notes:
                changes.append(f"Notes: '{old_bill.get('notes') or ''}' -> '{new_notes}'")
            if round_money(old_bill.get("net_total")) != net_total:
                changes.append(f"Net Total: Rs.{round_money(old_bill.get('net_total')):,.2f} -> Rs.{net_total:,.2f}")

            old_by_lot: dict[int, list[dict[str, Any]]] = {}
            for oi in old_items:
                old_by_lot.setdefault(int(oi["lot_id"]), []).append(oi)
            new_by_lot: dict[int, list[dict[str, Any]]] = {}
            for ni in new_items:
                new_by_lot.setdefault(int(ni["lot_id"]), []).append(ni)

            # Item-level readable summary diff
            fmt_line = lambda x: (
                f"{x['product_name_snapshot']} (Lot#{x['lot_id']} B:{x.get('batch_no_snapshot') or '-'}) "
                f"qty={x['qty']}, bonus={x.get('bonus_pct', 0)}%, MRP={x.get('mrp_snapshot', 0)}, "
                f"PTR={x.get('ptr', x.get('rate', 0))}, disc={x.get('discount_pct', 0)}%, gst={x.get('gst_pct', 0)}% = {x['line_total']}"
            )
            old_sigs = [fmt_line(x) for x in old_items]
            new_sigs = [fmt_line(x) for x in new_items]
            for s in old_sigs:
                if s not in new_sigs:
                    changes.append(f"Removed/Before: {s}")
            for s in new_sigs:
                if s not in old_sigs:
                    changes.append(f"Added/After: {s}")

            # Compute exact stock movement deltas per lot
            movements = []
            all_lots = sorted(set(old_by_lot.keys()) | set(new_by_lot.keys()))
            for lid in all_lots:
                old_q = round_qty(sum(float(x["qty"]) for x in old_by_lot.get(lid, [])))
                new_q = round_qty(sum(float(x["qty"]) for x in new_by_lot.get(lid, [])))
                diff = round_qty(old_q - new_q)  # + means returned to stock, - means extra taken out
                if diff != 0:
                    tc["movement_id"] += 1
                    movements.append(
                        {
                            "movement_id": tc["movement_id"],
                            "lot_id": lid,
                            "movement_type": "EDIT_RETURN" if diff > 0 else "EDIT_OUT",
                            "qty_delta": diff,
                            "source_doc_id": None,
                            "sale_bill_id": bill_id,
                            "reason": f"Modified {old_bill['bill_number']} (Rev #{int(old_bill.get('revision_no', 1)) + 1}): {reason}",
                            "created_at": now,
                        }
                    )

            new_rev = int(old_bill.get("revision_no", 1)) + 1
            new_bill = copy.deepcopy(old_bill)
            new_bill.update(
                {
                    "party_id": new_party_id,
                    "bill_date": new_date,
                    "subtotal": subtotal,
                    "bonus_total": bonus_total,
                    "discount_total": discount_total,
                    "tax_total": tax_total,
                    "net_total": net_total,
                    "notes": new_notes,
                    "revision_no": new_rev,
                    "updated_at": now,
                }
            )
            mod_log = list(new_bill.get("modification_log") or [])
            mod_log.append(
                {
                    "revision_no": new_rev,
                    "modified_at": now,
                    "modified_by": actor,
                    "reason": reason,
                    "prev_net_total": round_money(old_bill.get("net_total")),
                    "new_net_total": net_total,
                    "changes": changes or ["Saved with no numeric changes"],
                }
            )
            new_bill["modification_log"] = mod_log
            _recompute_payment_totals(new_bill)

            self._record_event(
                "sale_modified",
                {
                    "new_entities": staged_entities,
                    "bill": new_bill,
                    "items": new_items,
                    "movements": movements,
                    "counters": tc,
                },
                sync_immediately=False,
            )
            return self.get_sale_bill(bill_id)

    def record_bill_payment(
        self,
        bill_id: int,
        amount: float,
        pay_date: str = "",
        method: str = "Cash",
        reference: str = "",
        note: str = "",
        actor: str = "Owner",
    ) -> dict[str, Any]:
        amt = round_money(amount)
        if amt <= 0:
            raise ValueError("Installment amount must be greater than zero.")
        with self._lock:
            b = self._state["sale_bills"].get(str(bill_id))
            if not b:
                raise ValueError("Estimated Bill not found.")
            if b.get("is_void"):
                raise ValueError("Cannot record payment on a voided bill.")
            now = utc_now_iso()
            pid = int(self._state["counters"].get("payment_id", 0)) + 1
            entry = {
                "payment_id": pid,
                "date": (pay_date or date.today().isoformat()).strip(),
                "amount": amt,
                "method": (method or "Cash").strip(),
                "reference": (reference or "").strip(),
                "note": (note or "").strip(),
                "recorded_by": actor,
                "is_reversal": False,
                "reverses_payment_id": None,
                "created_at": now,
            }
            self._record_event("payment_recorded", {"bill_id": bill_id, "payment": entry, "updated_at": now})
            return self.get_sale_bill(bill_id)

    def reverse_bill_payment(self, bill_id: int, payment_id: int, reason: str, actor: str = "Owner") -> dict[str, Any]:
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise ValueError("A reason is required to reverse a payment entry.")
        with self._lock:
            b = self._state["sale_bills"].get(str(bill_id))
            if not b:
                raise ValueError("Estimated Bill not found.")
            payments = b.get("payments") or []
            target = next((p for p in payments if int(p["payment_id"]) == int(payment_id)), None)
            if not target:
                raise ValueError("Payment entry not found.")
            if target.get("is_reversal") or float(target.get("amount") or 0) <= 0:
                raise ValueError("Cannot reverse a reversal entry.")
            if any(int(p.get("reverses_payment_id") or 0) == int(payment_id) for p in payments):
                raise ValueError("That payment entry has already been reversed.")
            now = utc_now_iso()
            new_pid = int(self._state["counters"].get("payment_id", 0)) + 1
            rev_entry = {
                "payment_id": new_pid,
                "date": date.today().isoformat(),
                "amount": -round_money(target["amount"]),
                "method": target.get("method", "Cash"),
                "reference": f"REV#{payment_id}",
                "note": f"Reversal of #{payment_id}: {clean_reason}",
                "recorded_by": actor,
                "is_reversal": True,
                "reverses_payment_id": int(payment_id),
                "created_at": now,
            }
            self._record_event("payment_recorded", {"bill_id": bill_id, "payment": rev_entry, "updated_at": now})
            return self.get_sale_bill(bill_id)

    def create_sale_return(
        self, bill_id: int, items: list[dict[str, Any]], reason: str, actor: str = "Owner"
    ) -> dict[str, Any]:
        """Issue a partial/full Sale Return Credit Note (CN-YYYY-XXXX) without deleting the original bill."""
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise ValueError("A reason is required for a sale return / credit note.")
        if not items:
            raise ValueError("Select at least one item to return.")
        with self._lock:
            b = self._state["sale_bills"].get(str(bill_id))
            if not b:
                raise ValueError("Estimated Bill not found.")
            if b.get("is_void"):
                raise ValueError("Cannot create a return on a voided bill.")

            sold_by_id = {
                int(si["sale_item_id"]): si
                for si in self._state["sale_bill_items"].values()
                if int(si["bill_id"]) == int(bill_id)
            }
            returned_by_id: dict[int, float] = {}
            for cn in b.get("credit_notes") or []:
                for rit in cn.get("items") or []:
                    sid = int(rit["sale_item_id"])
                    returned_by_id[sid] = round_qty(returned_by_id.get(sid, 0.0) + float(rit.get("qty") or 0))

            now = utc_now_iso()
            tc = {k: int(v) for k, v in self._state["counters"].items()}
            tc["credit_note_no"] = int(tc.get("credit_note_no", 0)) + 1
            cn_number = f"CN-{date.today().year}-{tc['credit_note_no']:04d}"

            cn_items: list[dict[str, Any]] = []
            movements: list[dict[str, Any]] = []
            total_credit = 0.0

            for req in items:
                sid = int(req["sale_item_id"])
                si = sold_by_id.get(sid)
                if not si:
                    raise ValueError(f"Bill item #{sid} not found on this bill.")
                ret_qty = round_qty(req.get("qty"))
                if ret_qty <= 0:
                    raise ValueError("Return quantity must be greater than zero.")
                sold_qty = round_qty(si["qty"])
                max_ret = round_qty(sold_qty - returned_by_id.get(sid, 0.0))
                if ret_qty > max_ret:
                    raise ValueError(f"Cannot return {ret_qty} of {si['product_name_snapshot']}; max returnable is {max_ret}.")
                cond = str(req.get("condition") or "SALEABLE").strip().upper()
                if cond not in ("SALEABLE", "DAMAGED", "EXPIRED"):
                    raise ValueError("Return condition must be SALEABLE, DAMAGED, or EXPIRED.")

                credit_amt = round_money(ret_qty * (float(si["line_total"]) / sold_qty)) if sold_qty > 0 else 0.0
                total_credit = round_money(total_credit + credit_amt)
                lot_id = int(si["lot_id"])
                returned_by_id[sid] = round_qty(returned_by_id.get(sid, 0.0) + ret_qty)

                tc["movement_id"] += 1
                movements.append(
                    {
                        "movement_id": tc["movement_id"],
                        "lot_id": lot_id,
                        "movement_type": "SALE_RETURN",
                        "qty_delta": ret_qty,
                        "source_doc_id": None,
                        "sale_bill_id": bill_id,
                        "reason": f"{cn_number} ({cond}): {clean_reason}",
                        "recorded_by": actor,
                        "created_at": now,
                    }
                )
                if cond in ("DAMAGED", "EXPIRED"):
                    lot = self._state["stock_lots"].get(str(lot_id), {})
                    unit_cost = round_money(lot.get("purchase_rate"))
                    tc["movement_id"] += 1
                    movements.append(
                        {
                            "movement_id": tc["movement_id"],
                            "lot_id": lot_id,
                            "movement_type": "WRITE_OFF",
                            "qty_delta": -ret_qty,
                            "source_doc_id": None,
                            "sale_bill_id": bill_id,
                            "reason_code": cond,
                            "reason": f"[{cond}] Returned on {cn_number}: {clean_reason}",
                            "unit_cost": unit_cost,
                            "loss_value": round_money(ret_qty * unit_cost),
                            "recorded_by": actor,
                            "created_at": now,
                        }
                    )

                cn_items.append(
                    {
                        "sale_item_id": sid,
                        "lot_id": lot_id,
                        "product_name": si["product_name_snapshot"],
                        "batch_no": si.get("batch_no_snapshot", ""),
                        "qty": ret_qty,
                        "condition": cond,
                        "credit_amount": credit_amt,
                    }
                )

            cn_entry = {
                "cn_number": cn_number,
                "date": date.today().isoformat(),
                "amount": total_credit,
                "reason": clean_reason,
                "recorded_by": actor,
                "items": cn_items,
                "created_at": now,
            }
            self._record_event(
                "sale_return_recorded",
                {
                    "bill_id": bill_id,
                    "credit_note": cn_entry,
                    "movements": movements,
                    "counters": {"credit_note_no": tc["credit_note_no"], "movement_id": tc["movement_id"]},
                    "updated_at": now,
                },
            )
            return self.get_sale_bill(bill_id)

    def queue_bill_pdf_and_flush(self, bill: dict[str, Any], pdf_path: Path, overwrite: bool = False) -> None:
        rel = (bill.get("pdf_rel_path") or pdf_path.name).replace("\\", "/")
        remote_folder = f"{DRIVE_BILLS_DIR}/{rel.rsplit('/', 1)[0]}" if "/" in rel else DRIVE_BILLS_DIR
        remote_name = rel.rsplit("/", 1)[-1]
        self.queue_file_upload(pdf_path, remote_folder, remote_name, "application/pdf", overwrite=overwrite)
        self.flush_if_write_through()

    def get_sale_bill(self, bill_id: int) -> dict[str, Any] | None:
        with self._lock:
            s = self._state
            b = s["sale_bills"].get(str(bill_id))
            if not b:
                return None
            out = copy.deepcopy(b)
            stk = s["stockists"].get(str(b.get("stockist_id")), {})
            pty = s["parties"].get(str(b.get("party_id")), {})
            out["stockist_name"] = stk.get("name", "")
            out["stockist_phone"] = stk.get("phone", "")
            out["stockist_address"] = stk.get("address", "")
            out["stockist_gstin"] = stk.get("gstin", "")
            out["stockist_dl_no"] = stk.get("dl_no", "")
            out["party_name"] = pty.get("name", "")
            out["party_clinic"] = pty.get("clinic_name", "")
            out["party_phone"] = pty.get("phone", "")
            out["party_gstin"] = pty.get("gstin", "")
            out["party_dl_no"] = pty.get("dl_no", "")
            out["party_address"] = pty.get("address", "")
            out.setdefault("tax_mode", "INTRA")
            out.setdefault("bonus_total", 0.0)
            out.setdefault("revision_no", 1)
            out.setdefault("payments", [])
            out.setdefault("credit_notes", [])
            out.setdefault("modification_log", [])
            credit_total = round_money(sum(float(cn.get("amount") or 0) for cn in out["credit_notes"]))
            out["credit_total"] = credit_total
            net = round_money(out["net_total"])
            effective_net = round_money(max(net - credit_total, 0.0))
            out["effective_net"] = effective_net

            # Compute running balance on each payment ledger row
            running_paid = 0.0
            enriched_payments = []
            for p in out["payments"]:
                pc = copy.deepcopy(p)
                running_paid = round_money(running_paid + float(pc.get("amount") or 0))
                pc["running_paid"] = running_paid
                pc["running_due"] = round_money(max(effective_net - running_paid, 0.0))
                enriched_payments.append(pc)
            out["payments"] = enriched_payments
            out["balance_due"] = round_money(max(effective_net - float(out["amount_paid"]), 0.0)) if not out.get("is_void") else 0.0

            returned_map: dict[int, float] = {}
            for cn in out["credit_notes"]:
                for rit in cn.get("items") or []:
                    sid = int(rit["sale_item_id"])
                    returned_map[sid] = round_qty(returned_map.get(sid, 0.0) + float(rit.get("qty") or 0))

            items = []
            gst_buckets: dict[float, dict[str, float]] = {}
            tax_mode = out["tax_mode"]
            for si in sorted(s["sale_bill_items"].values(), key=lambda x: x["sale_item_id"]):
                if int(si["bill_id"]) != bill_id:
                    continue
                sic = copy.deepcopy(si)
                sic.setdefault("ptr", sic.get("rate", 0))
                sic.setdefault("bonus_pct", 0.0)
                sic.setdefault("bonus_amount", 0.0)
                lot = s["stock_lots"].get(str(si["lot_id"]), {})
                prod = s["products"].get(str(si.get("product_id")), {})
                sd = s["source_documents"].get(str(lot.get("source_doc_id")), {})
                comp = s["companies"].get(str(lot.get("company_id")), {})
                sic["hsn_snapshot"] = sic.get("hsn_snapshot") or lot.get("hsn_code") or prod.get("hsn_code", "")
                sic["pack_snapshot"] = sic.get("pack_snapshot") or lot.get("pack_size") or prod.get("pack_size", "")
                sic["returned_qty"] = returned_map.get(int(si["sale_item_id"]), 0.0)
                sic["returnable_qty"] = round_qty(max(float(si["qty"]) - sic["returned_qty"], 0.0))
                sic["source_doc_id"] = lot.get("source_doc_id")
                sic["source_bill_no"] = sd.get("bill_no", "")
                sic["source_company_name"] = comp.get("name") or sd.get("company_name_raw") or ""
                items.append(sic)

                rate_pct = round_money(sic.get("gst_pct"))
                calc = calc_bill_line_amounts(
                    float(sic["qty"]), float(sic["ptr"]), float(sic["bonus_pct"]), float(sic["discount_pct"]), rate_pct
                )
                taxable = round_money(calc["line_total"] - calc["tax_amount"])
                gb = gst_buckets.setdefault(rate_pct, {"gst_pct": rate_pct, "taxable": 0.0, "cgst": 0.0, "sgst": 0.0, "igst": 0.0, "total_tax": 0.0})
                gb["taxable"] = round_money(gb["taxable"] + taxable)
                if tax_mode == "INTER":
                    gb["igst"] = round_money(gb["igst"] + calc["tax_amount"])
                else:
                    half = round_money(calc["tax_amount"] / 2.0)
                    gb["cgst"] = round_money(gb["cgst"] + half)
                    gb["sgst"] = round_money(gb["sgst"] + (calc["tax_amount"] - half))
                gb["total_tax"] = round_money(gb["total_tax"] + calc["tax_amount"])
            out["items"] = items
            out["gst_summary"] = [gst_buckets[k] for k in sorted(gst_buckets.keys())]
            return out

    def list_sale_bills(
        self,
        stockist_id: int | None = None,
        party_id: int | None = None,
        status: str = "",
        date_from: str = "",
        date_to: str = "",
        search: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            s = self._state
            counts: dict[int, int] = {}
            for si in s["sale_bill_items"].values():
                counts[int(si["bill_id"])] = counts.get(int(si["bill_id"]), 0) + 1
            st_filter = status.strip().upper()
            q = search.strip().lower()

            bills = []
            total_billed = total_paid = total_due = 0.0
            for b in sorted(s["sale_bills"].values(), key=lambda x: int(x["bill_id"]), reverse=True):
                if stockist_id and int(b.get("stockist_id") or 0) != int(stockist_id):
                    continue
                if party_id and int(b.get("party_id") or 0) != int(party_id):
                    continue
                if st_filter and b.get("payment_status", "").upper() != st_filter:
                    continue
                if date_from and b.get("bill_date", "") < date_from:
                    continue
                if date_to and b.get("bill_date", "") > date_to:
                    continue
                stk = s["stockists"].get(str(b.get("stockist_id")), {})
                pty = s["parties"].get(str(b.get("party_id")), {})
                if q:
                    hay = " ".join([b.get("bill_number", ""), stk.get("name", ""), pty.get("name", ""), pty.get("clinic_name", "")]).lower()
                    if q not in hay:
                        continue
                item = copy.deepcopy(b)
                item["stockist_name"] = stk.get("name", "")
                item["party_name"] = pty.get("name", "")
                item["party_clinic"] = pty.get("clinic_name", "")
                item["party_phone"] = pty.get("phone", "")
                item["item_count"] = counts.get(int(b["bill_id"]), 0)
                item["payment_count"] = len(b.get("payments") or [])
                item["credit_total"] = round_money(sum(float(cn.get("amount") or 0) for cn in b.get("credit_notes") or []))
                item["effective_net"] = round_money(max(float(item["net_total"]) - item["credit_total"], 0.0))
                item["revision_no"] = int(b.get("revision_no") or 1)
                bal = round_money(max(item["effective_net"] - float(item["amount_paid"]), 0.0)) if not item.get("is_void") else 0.0
                item["balance_due"] = bal
                if not item.get("is_void"):
                    total_billed += item["effective_net"]
                    total_paid += float(item["amount_paid"])
                    total_due += bal
                bills.append(item)

            return {
                "bills": bills,
                "summary": {
                    "count": len(bills),
                    "total_billed": round_money(total_billed),
                    "total_paid": round_money(total_paid),
                    "total_due": round_money(total_due),
                },
            }

    def void_sale_bill(self, bill_id: int, reason: str, actor: str = "Owner") -> dict[str, Any]:
        with self._lock:
            b = self._state["sale_bills"].get(str(bill_id))
            if not b:
                raise ValueError("Bill not found.")
            if b.get("is_void"):
                raise ValueError("Bill is already voided.")
            now = utc_now_iso()
            mv_id = int(self._state["counters"]["movement_id"])
            movements = []
            for si in self._state["sale_bill_items"].values():
                if int(si["bill_id"]) == bill_id:
                    mv_id += 1
                    movements.append(
                        {
                            "movement_id": mv_id,
                            "lot_id": int(si["lot_id"]),
                            "movement_type": "VOID_RETURN",
                            "qty_delta": round_qty(si["qty"]),
                            "source_doc_id": None,
                            "sale_bill_id": bill_id,
                            "reason": f"Voided {b['bill_number']} by {actor}: {reason.strip()}",
                            "created_at": now,
                        }
                    )
            self._record_event(
                "sale_voided",
                {
                    "bill_id": bill_id,
                    "void_reason": f"{reason.strip()} (by {actor})",
                    "updated_at": now,
                    "movements": movements,
                    "max_movement_id": mv_id,
                },
                sync_immediately=False,
            )
            return self.get_sale_bill(bill_id)

    def get_ai_spend_summary(self) -> dict[str, Any]:
        with self._lock:
            by_prov: dict[str, dict[str, Any]] = {}
            for row in self._state["ai_usage_log"]:
                p = row["provider"]
                if p not in by_prov:
                    by_prov[p] = {
                        "provider": p, "calls": 0, "ok_calls": 0, "error_calls": 0,
                        "input_tokens": 0, "output_tokens": 0, "total_cost_usd": 0.0,
                    }
                d = by_prov[p]
                d["calls"] += 1
                if row.get("status") == "OK":
                    d["ok_calls"] += 1
                elif row.get("status") == "ERROR":
                    d["error_calls"] += 1
                d["input_tokens"] += int(row.get("input_tokens") or 0)
                d["output_tokens"] += int(row.get("output_tokens") or 0)
                d["total_cost_usd"] = round(d["total_cost_usd"] + float(row.get("estimated_cost_usd") or 0.0), 6)
            openai_spent = round(float(by_prov.get("openai", {}).get("total_cost_usd") or 0.0), 6)
            return {"by_provider": by_prov, "openai_spent_usd": openai_spent}

    def log_ai_usage(
        self,
        provider: str,
        model: str,
        status: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        estimated_cost_usd: float = 0.0,
        error_message: str = "",
    ) -> None:
        with self._lock:
            uid = int(self._state["counters"]["usage_id"]) + 1
            entry = {
                "usage_id": uid,
                "provider": provider,
                "model": model,
                "input_tokens": int(input_tokens),
                "output_tokens": int(output_tokens),
                "estimated_cost_usd": round(float(estimated_cost_usd), 6),
                "status": status,
                "error_message": error_message[:500],
                "created_at": utc_now_iso(),
            }
            self._record_event("ai_usage_logged", {"entry": entry}, sync_immediately=False)

    def get_analytics(
        self,
        stockist_id: int | None = None,
        low_stock_threshold: float = 10.0,
        expiring_days: int = 90,
        months: int = 12,
    ) -> dict[str, Any]:
        with self._lock:
            s = self._state
            today = date.today()
            cur_month = today.strftime("%Y-%m")
            cutoff_90 = (today.toordinal() - 90)
            threshold = max(round_qty(low_stock_threshold), 0.0)
            exp_window = max(int(expiring_days), 1)

            # 1. Monthly sales & pending + running cumulative totals + top due parties
            by_month: dict[str, dict[str, Any]] = {}
            due_by_party: dict[str, dict[str, Any]] = {}
            total_bills = 0
            pending_bills_count = 0

            for b in s["sale_bills"].values():
                if b.get("is_void"):
                    continue
                if stockist_id and int(b.get("stockist_id") or 0) != int(stockist_id):
                    continue
                bdate = (b.get("bill_date") or "")[:10]
                mo = bdate[:7] if re.match(r"^\d{4}-\d{2}$", bdate[:7]) else cur_month
                credit_tot = round_money(sum(float(cn.get("amount") or 0) for cn in b.get("credit_notes") or []))
                net = round_money(max(round_money(b.get("net_total")) - credit_tot, 0.0))
                paid = round_money(b.get("amount_paid"))
                due = round_money(max(net - paid, 0.0))

                row = by_month.setdefault(
                    mo,
                    {"month": mo, "bills_count": 0, "pending_bills_count": 0, "sale": 0.0, "paid": 0.0, "due": 0.0},
                )
                row["bills_count"] += 1
                row["sale"] = round_money(row["sale"] + net)
                row["paid"] = round_money(row["paid"] + paid)
                row["due"] = round_money(row["due"] + due)
                total_bills += 1

                if due > 0.005:
                    row["pending_bills_count"] += 1
                    pending_bills_count += 1
                    pid_key = str(b.get("party_id") or b.get("party_name") or "unknown")
                    pty = s["parties"].get(str(b.get("party_id")), {})
                    dp = due_by_party.setdefault(
                        pid_key,
                        {
                            "party_id": b.get("party_id"),
                            "party_name": pty.get("name") or "Unknown",
                            "party_phone": pty.get("phone", ""),
                            "pending_bills": 0,
                            "due": 0.0,
                            "oldest_bill_date": bdate or cur_month + "-01",
                        },
                    )
                    dp["pending_bills"] += 1
                    dp["due"] = round_money(dp["due"] + due)
                    if bdate and bdate < dp["oldest_bill_date"]:
                        dp["oldest_bill_date"] = bdate

            monthly_all = []
            cum_sale = cum_paid = cum_due = 0.0
            for mo in sorted(by_month.keys()):
                r = by_month[mo]
                cum_sale = round_money(cum_sale + r["sale"])
                cum_paid = round_money(cum_paid + r["paid"])
                cum_due = round_money(cum_due + r["due"])
                monthly_all.append(
                    {
                        **r,
                        "cumulative_sale": cum_sale,
                        "cumulative_paid": cum_paid,
                        "cumulative_due": cum_due,
                    }
                )

            monthly_sliced = monthly_all[-months:] if months and months > 0 else monthly_all
            cur_row = by_month.get(cur_month, {"bills_count": 0, "pending_bills_count": 0, "sale": 0.0, "paid": 0.0, "due": 0.0})

            top_due_parties = []
            for dp in due_by_party.values():
                try:
                    oldest_days = max((today - date.fromisoformat(dp["oldest_bill_date"])).days, 0)
                except ValueError:
                    oldest_days = 0
                top_due_parties.append({**dp, "oldest_days": oldest_days})
            top_due_parties.sort(key=lambda x: (-x["due"], -x["oldest_days"]))

            # 2. Recent 90-day net sold quantity per product (for velocity / days-left estimate)
            lot_map = s["stock_lots"]
            bal = self._lot_balances_map()
            sold_90_by_prod: dict[int, float] = {}
            for m in s["stock_movements"]:
                mtype = m.get("movement_type", "")
                if mtype not in ("OUT", "EDIT_OUT", "EDIT_RETURN", "VOID_RETURN", "SALE_RETURN"):
                    continue
                lid_str = str(m.get("lot_id"))
                lot = lot_map.get(lid_str)
                if not lot:
                    continue
                if stockist_id and int(lot.get("stockist_id") or 0) != int(stockist_id):
                    continue
                mdate_str = (m.get("created_at") or "")[:10]
                try:
                    if date.fromisoformat(mdate_str).toordinal() < cutoff_90:
                        continue
                except ValueError:
                    continue
                pid = int(lot["product_id"])
                # OUT / EDIT_OUT have negative qty_delta; returns have positive qty_delta
                sold_90_by_prod[pid] = round_qty(sold_90_by_prod.get(pid, 0.0) - float(m.get("qty_delta") or 0.0))

            # 3. Low / Out-of-stock (SELLABLE qty only — expired stock is NOT sellable!), Expiry & Write-offs
            sellable_qty_by_prod: dict[int, float] = {}
            expired_qty_by_prod: dict[int, float] = {}
            lots_by_prod: dict[int, int] = {}
            expiring: list[dict[str, Any]] = []
            expired_count = expiring_30_count = expiring_soon_count = 0
            sellable_stock_value = expired_stock_value = expiry_risk_value = 0.0

            for l in lot_map.values():
                if stockist_id and int(l.get("stockist_id") or 0) != int(stockist_id):
                    continue
                lid = int(l["lot_id"])
                pid = int(l["product_id"])
                avail = bal.get(lid, 0.0)
                enorm = l.get("expiry_norm", "")
                exp_stat = expiry_status(enorm, as_of=today)
                is_exp = exp_stat == "EXPIRED"
                lots_by_prod[pid] = lots_by_prod.get(pid, 0) + 1
                lot_val = round_money(avail * float(l.get("purchase_rate") or 0))
                if is_exp:
                    expired_qty_by_prod[pid] = round_qty(expired_qty_by_prod.get(pid, 0.0) + avail)
                    expired_stock_value = round_money(expired_stock_value + lot_val)
                    sellable_qty_by_prod.setdefault(pid, 0.0)
                else:
                    sellable_qty_by_prod[pid] = round_qty(sellable_qty_by_prod.get(pid, 0.0) + avail)
                    sellable_stock_value = round_money(sellable_stock_value + lot_val)

                if avail <= 0:
                    continue
                if not enorm or not re.match(r"^\d{4}-\d{2}$", enorm):
                    continue
                yr, mo_num = map(int, enorm.split("-"))
                exp_date = date(yr, 12, 31) if mo_num == 12 else date.fromordinal(date(yr, mo_num + 1, 1).toordinal() - 1)
                days_left = (exp_date - today).days
                if days_left > exp_window:
                    continue

                if days_left < 0:
                    bucket = "EXPIRED"
                    expired_count += 1
                elif days_left <= 30:
                    bucket = "30_DAYS"
                    expiring_30_count += 1
                else:
                    bucket = "SOON"
                    expiring_soon_count += 1

                expiry_risk_value = round_money(expiry_risk_value + lot_val)
                prod = s["products"].get(str(pid), {})
                stk = s["stockists"].get(str(l.get("stockist_id")), {})
                expiring.append(
                    {
                        "lot_id": lid,
                        "product_id": pid,
                        "product_name": prod.get("canonical_name", ""),
                        "stockist_name": stk.get("name", ""),
                        "batch_no": l.get("batch_no", ""),
                        "expiry_norm": enorm,
                        "days_left": days_left,
                        "bucket": bucket,
                        "available_qty": avail,
                        "purchase_rate": round_money(l.get("purchase_rate")),
                        "value_at_risk": lot_val,
                    }
                )
            expiring.sort(key=lambda x: (x["days_left"], -x["value_at_risk"]))

            # 4. Write-off / Disposal loss summary
            write_offs: list[dict[str, Any]] = []
            write_off_by_reason: dict[str, dict[str, Any]] = {}
            write_off_qty = write_off_value = 0.0
            for m in s["stock_movements"]:
                if m.get("movement_type") != "WRITE_OFF":
                    continue
                lot = lot_map.get(str(m.get("lot_id")))
                if not lot:
                    continue
                if stockist_id and int(lot.get("stockist_id") or 0) != int(stockist_id):
                    continue
                wqty = round_qty(abs(float(m.get("qty_delta") or 0.0)))
                wloss = round_money(m.get("loss_value") if m.get("loss_value") is not None else wqty * float(lot.get("purchase_rate") or 0))
                code = m.get("reason_code") or "OTHER"
                write_off_qty = round_qty(write_off_qty + wqty)
                write_off_value = round_money(write_off_value + wloss)
                rb = write_off_by_reason.setdefault(code, {"reason_code": code, "count": 0, "qty": 0.0, "loss_value": 0.0})
                rb["count"] += 1
                rb["qty"] = round_qty(rb["qty"] + wqty)
                rb["loss_value"] = round_money(rb["loss_value"] + wloss)
                prod = s["products"].get(str(lot.get("product_id")), {})
                write_offs.append(
                    {
                        "movement_id": m.get("movement_id"),
                        "lot_id": int(lot["lot_id"]),
                        "product_name": prod.get("canonical_name", ""),
                        "batch_no": lot.get("batch_no", ""),
                        "qty": wqty,
                        "loss_value": wloss,
                        "reason_code": code,
                        "reason": m.get("reason", ""),
                        "created_at": m.get("created_at", ""),
                    }
                )
            write_offs.sort(key=lambda x: int(x.get("movement_id") or 0), reverse=True)

            low_stock: list[dict[str, Any]] = []
            out_of_stock_count = low_stock_count = 0
            for pid, sell_qty in sellable_qty_by_prod.items():
                if sell_qty <= 0:
                    status = "OUT"
                    out_of_stock_count += 1
                elif sell_qty <= threshold:
                    status = "LOW"
                    low_stock_count += 1
                else:
                    continue
                prod = s["products"].get(str(pid), {})
                sold_90 = max(round_qty(sold_90_by_prod.get(pid, 0.0)), 0.0)
                daily_pace = sold_90 / 90.0
                days_left = round(sell_qty / daily_pace) if (sell_qty > 0 and daily_pace > 0) else None
                low_stock.append(
                    {
                        "product_id": pid,
                        "product_name": prod.get("canonical_name", ""),
                        "available_qty": sell_qty,
                        "expired_qty": expired_qty_by_prod.get(pid, 0.0),
                        "lots_count": lots_by_prod.get(pid, 0),
                        "sold_90d": sold_90,
                        "days_left": days_left,
                        "status": status,
                    }
                )
            low_stock.sort(key=lambda x: (0 if x["status"] == "OUT" else 1, x["available_qty"], -x["sold_90d"]))

            return {
                "params": {
                    "stockist_id": stockist_id,
                    "low_stock": threshold,
                    "expiring_days": exp_window,
                    "months": months,
                    "current_month": cur_month,
                },
                "summary": {
                    "total_bills": total_bills,
                    "pending_bills_count": pending_bills_count,
                    "cumulative_sale": cum_sale,
                    "cumulative_paid": cum_paid,
                    "cumulative_due": cum_due,
                    "current_month_bills": cur_row["bills_count"],
                    "current_month_sale": cur_row["sale"],
                    "current_month_paid": cur_row["paid"],
                    "current_month_due": cur_row["due"],
                    "current_month_pending_bills": cur_row["pending_bills_count"],
                    "out_of_stock_count": out_of_stock_count,
                    "low_stock_count": low_stock_count,
                    "expired_count": expired_count,
                    "expiring_30_count": expiring_30_count,
                    "expiring_soon_count": expiring_soon_count,
                    "sellable_stock_value": sellable_stock_value,
                    "expired_stock_value": expired_stock_value,
                    "expiry_risk_value": expiry_risk_value,
                    "write_off_count": len(write_offs),
                    "write_off_qty": write_off_qty,
                    "write_off_value": write_off_value,
                },
                "monthly": monthly_sliced,
                "low_stock": low_stock,
                "expiring": expiring,
                "write_off_by_reason": sorted(write_off_by_reason.values(), key=lambda x: -x["loss_value"]),
                "write_offs": write_offs[:30],
                "top_due_parties": top_due_parties[:20],
            }


class TenantManager:
    """Caches one isolated InventoryStore per tenant workspace (zero cross-tenant interference)."""

    def __init__(self, drive_client: GoogleDriveClient | None = None, write_through: bool | None = None) -> None:
        self._lock = threading.RLock()
        self._stores: dict[str, InventoryStore] = {}
        self._write_through = write_through
        if drive_client is not None:
            self.drive: GoogleDriveClient | None = drive_client
        elif STORAGE_MODE == "gdrive" and GDRIVE_CONFIGURED:
            self.drive = GoogleDriveClient(
                client_id=GDRIVE_CLIENT_ID,
                client_secret=GDRIVE_CLIENT_SECRET,
                refresh_token=GDRIVE_REFRESH_TOKEN,
                root_folder_id=GDRIVE_ROOT_FOLDER_ID,
                root_folder_name=GDRIVE_ROOT_FOLDER_NAME,
            )
        else:
            self.drive = None

    def get_store(
        self, tenant_id: str, check_remote: bool = False, business_name: str = "", min_seq: int = 0
    ) -> InventoryStore:
        tid = tenant_id or "default"
        with self._lock:
            st = self._stores.get(tid)
            if st is None:
                st = InventoryStore(
                    tenant_id=tid,
                    drive_client=self.drive,
                    write_through=self._write_through,
                    business_name=business_name,
                )
                self._stores[tid] = st
        st.ensure_ready(check_remote=check_remote, min_seq=min_seq)
        return st

    def get_user_drive_store(
        self,
        owner_id: str,
        refresh_token: str,
        client_id: str,
        client_secret: str,
        root_folder_name: str = "inventory-manager",
        check_remote: bool = False,
        business_name: str = "",
        min_seq: int = 0,
    ) -> InventoryStore:
        """Connect directly to an individual user's OWN Google Drive (cached in memory per user!)."""
        cache_key = f"gdrive_{owner_id}"
        with self._lock:
            st = self._stores.get(cache_key)
            if st is None:
                user_drive = GoogleDriveClient(
                    client_id=client_id,
                    client_secret=client_secret,
                    refresh_token=refresh_token,
                    root_folder_id="",
                    root_folder_name=root_folder_name,
                )
                # Use tenant_id='default' so the folder inside THEIR OWN Drive is clean:
                # inventory-manager/bills/, intake_photos/, _system/state.json!
                st = InventoryStore(
                    tenant_id="default",
                    drive_client=user_drive,
                    write_through=self._write_through,
                    cache_base_dir=APP_CACHE_DIR / "user_drives" / owner_id,
                    business_name=business_name,
                )
                self._stores[cache_key] = st
            elif st.drive is not None and refresh_token and st.drive.refresh_token != refresh_token:
                st.drive.refresh_token = refresh_token
                st.drive._access_token = ""
        st.ensure_ready(check_remote=check_remote, min_seq=min_seq)
        return st

    def shutdown_all(self) -> None:
        with self._lock:
            stores = list(self._stores.values())
        for st in stores:
            st.shutdown()


tenant_manager = TenantManager()
# Backwards-compat default handle used by AI extractor fallback logging
store = tenant_manager.get_store("default") if False else None  # initialized lazily via tenant_manager
