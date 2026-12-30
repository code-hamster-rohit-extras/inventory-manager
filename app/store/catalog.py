"""Business settings and the master lists: companies, stockists, parties and products."""
from __future__ import annotations

import re
from typing import Any

from ..clock import utc_now_iso
from ..domain.values import clean_name, clean_text, normalize_text
from ..errors import Conflict, InvalidInput, NotFound
from .engine import Change, StoreEngine
from .records import CONTACTS, Record, new_contact, new_product
from .rules import used_by
from .state import DEFAULT_SETTINGS, TABLES, State, find

_GSTIN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]$")


def _gstin(value: Any, current: str = "") -> str:
    """GST number in its usual spelling. A value that is already stored may stay as it is."""
    text = re.sub(r"\s+", "", clean_text(value)).upper()
    if text and text != current and not _GSTIN.match(text):
        raise InvalidInput(f"'{text[:20]}' is not a valid GSTIN. It has 15 characters, for example 27ABCDE1234F1Z5.")
    return text


def maker_name(state: State, product: Record) -> str:
    """Current name of the product's company, even if the company was renamed later."""
    company = state["companies"].get(str(product.get("company_id"))) or {}
    return company.get("name") or product.get("manufacturer") or ""


class CatalogOps(StoreEngine):
    # ---------- Settings ----------

    def get_settings(self) -> dict[str, str]:
        with self._lock:
            return dict(self._state["settings"])

    def update_settings(self, updates: dict[str, Any]) -> dict[str, str]:
        def build(state: State, _ids: Any) -> Change | None:
            current = state["settings"]
            new = {key: clean_text(value) for key, value in updates.items() if key in DEFAULT_SETTINGS and value is not None}
            if "business_gstin" in new:
                new["business_gstin"] = _gstin(new["business_gstin"], current.get("business_gstin", ""))
            if new.get("business_name") == "":
                raise InvalidInput("Business name is required.")
            changed = {key: value for key, value in new.items() if value != current.get(key)}
            return Change({"updates": changed}) if changed else None

        self.commit("update_settings", build)
        return self.get_settings()

    # ---------- Lists for the forms ----------

    def get_meta(self) -> dict[str, Any]:
        with self._lock:
            state = self._state
            company_ids = {row["normalized_name"]: row["company_id"] for row in state["companies"].values()}
            meta: dict[str, Any] = {
                table: sorted(
                    ({id_field: row[id_field], "name": row["name"], **{key: row.get(key) or "" for key in fields}} for row in state[table].values()),
                    key=lambda row: row["name"].lower(),
                )
                for table, (id_field, _label, fields) in CONTACTS.items()
            }
            meta["products"] = sorted(
                (
                    {
                        "product_id": row["product_id"],
                        "canonical_name": row["canonical_name"],
                        "company_id": row.get("company_id") or company_ids.get(normalize_text(row.get("manufacturer"))),
                        "manufacturer": maker_name(state, row),
                        "pack_size": row.get("pack_size") or "",
                        "hsn_code": row.get("hsn_code") or "",
                    }
                    for row in state["products"].values()
                ),
                key=lambda row: row["canonical_name"].lower(),
            )
            meta["settings"] = dict(state["settings"])
            return meta

    # ---------- Companies, stockists, parties ----------

    def save_contact(self, table: str, name: Any, details: dict[str, Any], record_id: int | None = None, request_id: str = "") -> Record:
        """Add a record, or change one. Details that are left out (None) stay as they are."""
        id_field, label, fields = CONTACTS[table]
        cleaned = clean_name(name)
        if not cleaned:
            raise InvalidInput(f"{label} name is required.")

        def build(state: State, _ids: Any) -> Change | None:
            current = find(state, table, record_id) if record_id else {}
            if current is None:
                raise NotFound(f"{label} not found. It may have been deleted.")
            _check_unique(state, table, cleaned, current.get(id_field), "name", label)
            values = {key: clean_text(details[key]) for key in fields if details.get(key) is not None}
            if "gstin" in values:
                values["gstin"] = _gstin(values["gstin"], current.get("gstin", ""))
            if not current:
                return _saved(table, id_field, new_contact(table, cleaned, values))
            return _saved(table, id_field, current, {"name": cleaned, "normalized_name": normalize_text(cleaned), **values})

        return self._saved_record(table, self.commit("catalog_saved", build, request_id=request_id) or record_id)

    # ---------- Products ----------

    def save_product(self, name: Any, details: dict[str, Any], record_id: int | None = None, request_id: str = "") -> Record:
        cleaned = clean_name(name)
        if not cleaned:
            raise InvalidInput("Product name is required.")

        def build(state: State, _ids: Any) -> Change | None:
            current = find(state, "products", record_id) if record_id else {}
            if current is None:
                raise NotFound("Product not found. It may have been deleted.")
            _check_unique(state, "products", cleaned, current.get("product_id"), "canonical_name", "Product")
            values: Record = {key: clean_text(details[key]) for key in ("hsn_code", "pack_size") if details.get(key) is not None}
            if "company_id" in details:
                company = find(state, "companies", details["company_id"]) if details["company_id"] else {}
                if company is None:
                    raise NotFound("The selected company no longer exists.")
                values.update(company_id=company.get("company_id"), manufacturer=company.get("name", ""))
            if not current:
                return _saved("products", "product_id", new_product(cleaned, values))
            return _saved("products", "product_id", current, {"canonical_name": cleaned, "normalized_name": normalize_text(cleaned), **values})

        return self._saved_record("products", self.commit("catalog_saved", build, request_id=request_id) or record_id)

    def delete_record(self, table: str, record_id: int) -> None:
        label = "Product" if table == "products" else CONTACTS[table][1]

        def build(state: State, _ids: Any) -> Change:
            record = find(state, table, record_id)
            if record is None:
                raise NotFound(f"{label} not found. It may already have been deleted.")
            target = int(record[TABLES[table]])
            if user := used_by(state, table, target):
                raise Conflict(f"This {label.lower()} cannot be deleted because it is used in {user}.", code="in_use")
            return Change({"table_key": table, "id_val": target}, target)

        self.commit("catalog_deleted", build)

    def _saved_record(self, table: str, record_id: Any) -> Record:
        with self._lock:
            return dict(find(self._state, table, record_id) or {})


def _check_unique(state: State, table: str, name: str, own_id: int | None, name_field: str, label: str) -> None:
    normalized = normalize_text(name)
    for row in state[table].values():
        if row["normalized_name"] == normalized and int(row[TABLES[table]]) != int(own_id or 0):
            raise Conflict(f"{label} '{row[name_field]}' already exists.", code="already_exists")


def _saved(table: str, id_field: str, current: Record, values: Record | None = None) -> Change | None:
    """Event for a new record, or for the fields of an existing one that really changed."""
    payload: dict[str, Any] = {"table_key": table, "id_col": id_field, "record": current}
    if values is not None:
        patch = {key: value for key, value in values.items() if value != current.get(key)}
        if not patch:
            return None
        if table == "products":
            patch["updated_at"] = utc_now_iso()
        payload.update(record={**current, **patch}, patch=patch)
    return Change(payload, current[id_field])
