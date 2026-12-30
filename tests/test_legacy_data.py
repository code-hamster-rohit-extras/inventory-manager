"""Data written by earlier versions of the app must keep loading.

The files in tests/data were produced by running those versions: schema_v1.json (parties and doctors,
running payment totals) and schema_v2.json (the version before the event log could be merged). Each holds
the Drive files, and the stock and bills that the old version showed for them.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from .helpers import add_stock, sell, without_volatile

DATA = Path(__file__).parent / "data"
VERSIONS = ("schema_v1", "schema_v2")


@pytest.fixture(params=VERSIONS)
def legacy(request, google):
    """Fills the fake Drive with the old files and returns what the old version showed."""
    content = json.loads((DATA / f"{request.param}.json").read_text(encoding="utf-8"))
    folders = {"": google._create({"name": "inventory-manager", "mimeType": "application/vnd.google-apps.folder"}, b"")["id"]}
    for path, document in content["files"].items():
        *parents, name = path.split("/")
        for depth in range(1, len(parents) + 1):
            folder = "/".join(parents[:depth])
            if folder not in folders:
                meta = {"name": parents[depth - 1], "mimeType": "application/vnd.google-apps.folder", "parents": [folders["/".join(parents[: depth - 1])]]}
                folders[folder] = google._create(meta, b"")["id"]
        google._create({"name": name, "parents": [folders["/".join(parents)]]}, json.dumps(document).encode())
    return content["expected"]


def shown(store) -> dict:
    """The same facts that were recorded from the old version."""
    bills = {}
    for row in store.list_sale_bills()["bills"]:
        bill = store.get_sale_bill(row["bill_id"])
        keys = ("bill_id", "bill_number", "net_total", "amount_paid", "balance_due", "payment_status", "is_void")
        bills[str(bill["bill_id"])] = {
            **{key: bill[key] for key in keys}, "party": bill["party_name"], "lines": [item["line_total"] for item in bill["items"]],
        }
    return {
        "stock": {lot_id: store.available(int(lot_id)) for lot_id in store._state["stock_lots"]},
        "bills": bills,
        "last_event_seq": store.last_seq,
    }


@pytest.mark.parametrize("write_through", [True, False], ids=["vercel", "own computer"])
def test_shows_the_same_stock_and_bills(legacy, server, write_through):
    store = server("A", write_through=write_through)
    assert shown(store) == legacy
    store.get_analytics()
    for lot_id in store._state["stock_lots"]:
        assert store.get_lot_trace(int(lot_id))["movements"]
    for doc in store.list_source_documents():
        assert store.get_source_document(doc["doc_id"])["items"]


def test_work_continues_where_it_stopped(legacy, server):
    store = server("A")
    highest = max(bill["bill_number"] for bill in legacy["bills"].values())
    lot = next(lot for group in store.list_grouped_inventory() for lot in group["lots"] if lot["product_id"] == 1 and lot["available_qty"] > 10)
    before = lot["available_qty"]
    bill = sell(store, lot, 3, party="dr rao")
    assert int(bill["bill_number"][-4:]) == int(highest[-4:]) + 1
    assert bill["party_id"] == next(row["party_id"] for row in store.get_meta()["parties"] if row["name"] == "Dr Rao")
    assert store.available(lot["lot_id"]) == before - 3
    for number in range(20):  # beyond the next compaction
        add_stock(store, f"Product {number}")
    store.record_bill_payment(bill["bill_id"], bill["net_total"])
    fresh = server("B")
    assert without_volatile(fresh) == without_volatile(store)
    assert {key: value for key, value in shown(fresh)["bills"].items() if key in legacy["bills"]} == legacy["bills"]


def test_old_payments_can_be_reversed(legacy, server):
    store = server("A")
    bill_id = next(int(key) for key, bill in legacy["bills"].items() if bill["payment_status"] == "PARTIAL")
    payments = store.get_sale_bill(bill_id)["payments"]
    open_ones = [row for row in payments if not row["is_reversal"] and not row["is_reversed"]]
    bill = store.reverse_bill_payment(bill_id, open_ones[-1]["payment_id"], "wrong bill")
    assert bill["amount_paid"] == pytest.approx(legacy["bills"][str(bill_id)]["amount_paid"] - open_ones[-1]["amount"])


@pytest.mark.parametrize("legacy", ["schema_v2"], indirect=True)
def test_expiries_that_the_old_version_could_not_read(legacy, server):
    store = server("A")
    expiries = {lot["batch_no"]: lot["expiry_norm"] for group in store.list_grouped_inventory(include_zero=True) for lot in group["lots"]}
    assert expiries == {"D1": "2030-05", "A1": "2027-05", "P1": "2027-05", "S1": "2020-01", "D2": "2031-01"}


def test_backup_of_the_old_version_can_be_restored(store, request):
    for version in VERSIONS:
        content = json.loads((DATA / f"{version}.json").read_text(encoding="utf-8"))
        counts = store.restore_backup(content["files"]["_system/state.json"])
        assert counts["sale_bills"] and counts["stock_lots"]
        assert store.list_sale_bills()["bills"][0]["party_name"]
