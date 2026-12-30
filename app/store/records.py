"""Companies, stockists, parties and products that a change mentions by name."""
from __future__ import annotations

from typing import Any

from ..clock import utc_now_iso
from ..domain.values import clean_name, clean_text, normalize_text
from ..errors import InvalidInput
from .ids import new_id
from .rules import fill_gaps
from .state import State, find

Record = dict[str, Any]

CONTACTS = {  # table -> (id field, label, editable fields besides the name)
    "companies": ("company_id", "Company", ("phone", "address", "gstin", "dl_no")),
    "stockists": ("stockist_id", "Stockist", ("phone", "address", "gstin", "dl_no")),
    "parties": ("party_id", "Party", ("clinic_name", "phone", "address", "gstin", "dl_no")),
}


def new_contact(table: str, name: str, details: dict[str, str]) -> Record:
    id_field, _label, fields = CONTACTS[table]
    return {
        id_field: new_id(),
        "name": name,
        "normalized_name": normalize_text(name),
        **dict.fromkeys(fields, ""),
        **details,
        "notes": "",
        "created_at": utc_now_iso(),
    }


def new_product(name: str, details: Record) -> Record:
    now = utc_now_iso()
    return {
        "product_id": new_id(),
        "canonical_name": name,
        "normalized_name": normalize_text(name),
        "company_id": None,
        "manufacturer": "",
        "hsn_code": "",
        "pack_size": "",
        "category": "",
        "aliases": [],
        **details,
        "created_at": now,
        "updated_at": now,
    }


class NamedRecords:
    """Finds records by name and collects the ones that have to be added or completed."""

    def __init__(self, state: State) -> None:
        self._state = state
        self._changed: dict[str, dict[int, Record]] = {}
        self._index: dict[str, dict[str, int]] = {}

    def _find(self, table: str, id_field: str, name: str) -> Record | None:
        if table not in self._index:
            rows = self._state[table].values()
            index = {normalize_text(alias): row[id_field] for row in rows for alias in row.get("aliases") or []}
            index.update({row["normalized_name"]: row[id_field] for row in rows})
            self._index[table] = index
        record_id = self._index[table].get(normalize_text(name))
        return None if record_id is None else self.get(table, record_id)

    def get(self, table: str, record_id: Any) -> Record | None:
        """A record as it will be after this change."""
        return self._changed.get(table, {}).get(int(record_id or 0)) or find(self._state, table, record_id)

    def _keep(self, table: str, id_field: str, record: Record) -> Record:
        self._changed.setdefault(table, {})[record[id_field]] = record
        self._index[table][record["normalized_name"]] = record[id_field]
        return record

    def contact(self, table: str, name: Any, **details: Any) -> Record:
        """The record with this name. Missing details are filled in; existing ones are never overwritten."""
        id_field, label, _fields = CONTACTS[table]
        cleaned = clean_name(name)
        if not cleaned:
            raise InvalidInput(f"{label} name is required.")
        given = {key: text for key, value in details.items() if (text := clean_text(value))}
        existing = self._find(table, id_field, cleaned)
        if existing is None:
            return self._keep(table, id_field, new_contact(table, cleaned, given))
        completed = fill_gaps(existing, given)
        return existing if completed == existing else self._keep(table, id_field, completed)

    def product(self, name: Any, *, product_id: Any = None, company_id: Any = None, **details: Any) -> Record:
        """The product with this name, one of its other names, or the one picked by ``product_id``."""
        cleaned = clean_name(name)
        if not cleaned:
            raise InvalidInput("Product name is required.")
        given = {key: text for key, value in details.items() if (text := clean_text(value))}
        if company_id:
            given["company_id"] = int(company_id)
        picked = self.get("products", product_id) if product_id else None
        existing = self._find("products", "product_id", cleaned)
        if picked and existing is None:  # remember how this supplier writes the name
            existing, given["aliases"] = picked, [cleaned]
        if existing is None:
            return self._keep("products", "product_id", new_product(cleaned, given))
        aliases = given.pop("aliases", [])
        completed = fill_gaps(existing, given)
        if completed == existing and not aliases:
            return existing
        return self._keep("products", "product_id", fill_gaps(completed, {"aliases": aliases, "updated_at": utc_now_iso()}))

    def payload(self) -> dict[str, Any]:
        contacts = [
            [table, CONTACTS[table][0], record]
            for table, records in self._changed.items() if table in CONTACTS
            for record in records.values()
        ]
        return {"new_entities": contacts, "new_or_updated_products": list(self._changed.get("products", {}).values())}
