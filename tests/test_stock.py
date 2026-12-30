"""Intake, stock corrections, master lists and the dashboard figures."""
from __future__ import annotations

from datetime import date

import pytest

from app.errors import Conflict, InvalidInput, NotFound

from .helpers import add_stock, give_back, sell


def intake(store, *items, **header):
    base = {"stockist_name": "Raj Medical", "company_name": "Cipla", "bill_no": "C-1", "bill_date": "2026-12-01"}
    line = {"product_name": "Dolo 650", "batch_no": "b 1", "expiry_date": "12/2030", "qty": 10, "purchase_rate": 10, "mrp": 20, "sale_rate": 15, "gst_pct": 12}
    return store.commit_intake({**base, **header, "items": [{**line, **item} for item in items or [{}]]})


# ---------- Intake ----------

def test_intake_creates_stock(store):
    result = intake(store, {"qty": 10, "free_qty": 2}, {"product_name": "Pan D", "batch_no": "P9", "qty": 5})
    assert result["lots_created"] == 2
    assert [(row["product_name"], row["batch_no"], row["qty_added"]) for row in result["items"]] == [("Dolo 650", "B1", 12), ("Pan D", "P9", 5)]
    doc = store.get_source_document(result["doc_id"])
    assert (doc["company_name"], doc["stockist_name"], doc["bill_no"], len(doc["items"])) == ("Cipla", "Raj Medical", "C-1", 2)
    assert doc["grand_total"] == pytest.approx(112 + 56)


def test_same_batch_on_two_lines_is_one_lot_unless_the_price_differs(store):
    assert intake(store, {"qty": 10}, {"qty": 0, "free_qty": 3})["lots_created"] == 1
    assert intake(store, {"qty": 10}, {"qty": 1, "purchase_rate": 9}, bill_no="C-2")["lots_created"] == 2


def test_same_bill_twice_needs_a_confirmation(store):
    first = intake(store)
    with pytest.raises(Conflict) as problem:
        intake(store, bill_no=" c-1 ")
    assert problem.value.code == "duplicate_bill" and problem.value.details["doc_id"] == first["doc_id"]
    assert intake(store, allow_duplicate=True)["doc_id"] != first["doc_id"]
    assert intake(store, bill_date="2025-12-01")["doc_id"]  # another year may use the same number
    assert [doc["doc_id"] for doc in store.find_duplicate_documents("cipla", "C-1", "")][-1] == first["doc_id"]


@pytest.mark.parametrize(("item", "message"), [
    ({"product_name": "  "}, "Line 1 has no product name"), ({"qty": 0}, "Enter a quantity for 'Dolo 650'"), ({"qty": -1}, "cannot be negative"),
    ({"expiry_date": "soon"}, "Expiry of 'Dolo 650' 'soon'"), ({"mrp": 10, "sale_rate": 15}, "higher than its MRP"), ({"gst_pct": 120}, "between 0 and 100"),
    ({"qty": 1e12}, "too large"),
])
def test_bad_intake_lines_are_named(store, item, message):
    with pytest.raises(InvalidInput, match=message):
        intake(store, item)
    assert not store.list_source_documents() and not store.get_meta()["products"]


def test_missing_price_uses_the_mrp(store):
    lot = intake(store, {"sale_rate": 0, "mrp": 20})["items"][0]
    assert store.get_lot_trace(lot["lot_id"])["lot"]["sale_rate"] == 20


def test_supplier_spelling_is_remembered(store):
    product = store.save_product("Dolo 650", {})
    intake(store, {"product_name": "DOLO-650 TAB", "matched_product_id": product["product_id"]})
    again = intake(store, {"product_name": "dolo-650  tab"}, bill_no="C-2")["items"][0]
    assert again["product_id"] == product["product_id"] and len(store.get_meta()["products"]) == 1
    assert store.list_grouped_inventory(search="650 tab")


# ---------- Stock list ----------

def test_stock_list_sorts_by_expiry_and_filters(store):
    late, early = add_stock(store, "Dolo", batch_no="LATE9", expiry_date="12/2031"), add_stock(store, "Dolo", batch_no="EARLY", expiry_date="06/2030")
    add_stock(store, "Old", batch_no="O", expiry_date="01/2020")
    empty = add_stock(store, "Empty", qty=5)
    sell(store, empty, 5)
    everything = store.list_grouped_inventory()
    assert [group["canonical_name"] for group in everything] == ["Dolo", "Old"]
    assert [lot["lot_id"] for lot in everything[0]["lots"]] == [early["lot_id"], late["lot_id"]]
    assert [group["canonical_name"] for group in store.list_grouped_inventory(include_zero=True)] == ["Dolo", "Empty", "Old"]
    assert [group["canonical_name"] for group in store.list_grouped_inventory(exclude_expired=True)] == ["Dolo"]
    assert [lot["batch_no"] for group in store.list_grouped_inventory(search="Dolo late9") for lot in group["lots"]] == ["LATE9"]
    assert store.list_grouped_inventory(stockist_id=12345) == [] and store.get_active_product_count() == 2
    old = next(group for group in everything if group["canonical_name"] == "Old")
    assert (old["sellable_qty"], old["expired_qty"], old["expired_stock_value"]) == (0, 100, 1000)


def test_batch_history_tells_the_whole_story(store):
    lot = add_stock(store, qty=20, bill_no="C-9")
    bill = give_back(store, sell(store, lot, 5), 2)
    store.write_off_lot(lot["lot_id"], 1, "DAMAGED", "broken")
    trace = store.get_lot_trace(lot["lot_id"])
    assert trace["origin_document"]["bill_no"] == "C-9"
    assert [(move["movement_type"], move["qty_delta"]) for move in trace["movements"]] == [("IN", 20), ("OUT", -5), ("SALE_RETURN", 2), ("WRITE_OFF", -1)]
    assert trace["movements"][1]["sale_bill_number"] == bill["bill_number"] and trace["movements"][1]["party_name"] == "Dr Sharma"
    assert [sale["bill_number"] for sale in trace["forward_sales"]] == [bill["bill_number"]]
    with pytest.raises(NotFound):
        store.get_lot_trace(999)


# ---------- Corrections ----------

def test_open_form_cannot_undo_a_sale(store):
    lot = add_stock(store, qty=100)
    sell(store, lot, 30)
    unchanged = store.modify_lot(lot["lot_id"], {"rack_location": "A1", "available_qty": 100, "expected_available_qty": 100})
    assert unchanged["available_qty"] == 70 and unchanged["changes"] == ["Rack: - -> A1"]
    with pytest.raises(Conflict) as problem:
        store.modify_lot(lot["lot_id"], {"available_qty": 95, "expected_available_qty": 100})
    assert problem.value.code == "stock_changed" and problem.value.details["available_qty"] == 70
    assert store.modify_lot(lot["lot_id"], {"available_qty": 65, "expected_available_qty": 70})["available_qty"] == 65


def test_lot_edit_changes_only_what_was_sent(store):
    lot = add_stock(store)
    before = store.get_lot_trace(lot["lot_id"])["lot"]
    changes = store.modify_lot(lot["lot_id"], {"mrp": 25, "batch_no": "x 9", "expiry_date": "06/2031", "product_name": "Renamed", "reason": "label"}, actor="Asha")["changes"]
    after = store.get_lot_trace(lot["lot_id"])["lot"]
    assert (after["mrp"], after["batch_no"], after["expiry_norm"], after["product_name"]) == (25, "X9", "2031-06", "Renamed")
    assert after["purchase_rate"] == before["purchase_rate"] and after["available_qty"] == before["available_qty"]
    assert len(changes) == 4 and after["modification_log"][0]["edited_by"] == "Asha"
    assert store.modify_lot(lot["lot_id"], {"mrp": 25})["changes"] == []


@pytest.mark.parametrize("edit", [{"gst_pct": 500}, {"mrp": 5}, {"sale_rate": 50}, {"expiry_date": "never"}, {"available_qty": -1}, {"purchase_rate": "x"}])
def test_impossible_lot_edits_are_refused(store, edit):
    lot = add_stock(store)
    with pytest.raises(InvalidInput):
        store.modify_lot(lot["lot_id"], edit)
    assert not store.get_lot_trace(lot["lot_id"])["lot"]["modification_log"]


def test_write_off(store):
    lot = add_stock(store, qty=10, expiry_date="01/2020")
    part = store.write_off_lot(lot["lot_id"], 4, "damaged", "leaking")
    assert (part["removed_qty"], part["available_qty"], part["loss_value"], part["is_disposed"]) == (4, 6, 40, False)
    rest = store.write_off_lot(lot["lot_id"], None, "EXPIRED", "old")
    assert (rest["removed_qty"], rest["available_qty"], rest["is_disposed"]) == (6, 0, True)
    for args in ((1, "EXPIRED", "x"), (1, "BORED", "x"), (1, "EXPIRED", " ")):
        with pytest.raises(InvalidInput):
            store.write_off_lot(lot["lot_id"], *args)
    summary = store.get_analytics()["summary"]
    assert (summary["write_off_count"], summary["write_off_qty"], summary["write_off_value"]) == (2, 10, 100)


def test_adjustment(store):
    lot = add_stock(store, qty=10)
    assert store.adjust_lot_stock(lot["lot_id"], -3, "count")["available_qty"] == 7
    for delta, reason in ((-8, "count"), (0, "count"), (1, ""), (float("nan"), "count")):
        with pytest.raises(InvalidInput):
            store.adjust_lot_stock(lot["lot_id"], delta, reason)


# ---------- Master lists ----------

def test_contacts(store):
    company = store.save_contact("companies", " Sun  Pharma ", {"phone": "123", "gstin": "27abcde1234f1z5"})
    assert (company["name"], company["gstin"]) == ("Sun Pharma", "27ABCDE1234F1Z5")
    with pytest.raises(Conflict) as problem:
        store.save_contact("companies", "SUN PHARMA", {})
    assert problem.value.code == "already_exists"
    edited = store.save_contact("companies", "Sun Pharma Ltd", {"address": "Mumbai"}, company["company_id"])
    assert (edited["name"], edited["phone"], edited["address"]) == ("Sun Pharma Ltd", "123", "Mumbai")
    assert store.save_contact("companies", "Sun Pharma Ltd", {"phone": ""}, company["company_id"])["phone"] == ""
    with pytest.raises(InvalidInput, match="not a valid GSTIN"):
        store.save_contact("companies", "Other", {"gstin": "123"})
    with pytest.raises(NotFound):
        store.save_contact("companies", "Ghost", {}, 999)
    store.delete_record("companies", company["company_id"])
    assert store.get_meta()["companies"] == []


def test_records_in_use_cannot_be_deleted(store):
    lot = add_stock(store)
    bill = sell(store, lot)
    meta = store.get_meta()
    for table, record_id, use in (
        ("companies", meta["companies"][0]["company_id"], "stock"), ("products", lot["product_id"], "stock"),
        ("stockists", lot["stockist_id"], "stock"), ("parties", bill["party_id"], "bills"),
    ):
        with pytest.raises(Conflict, match=use) as problem:
            store.delete_record(table, record_id)
        assert problem.value.code == "in_use"


def test_renamed_company_is_shown_with_its_new_name_everywhere(store):
    lot = add_stock(store, company="Cipla")
    company = store.get_meta()["companies"][0]
    store.save_contact("companies", "Cipla Ltd", {}, company["company_id"])
    assert store.list_grouped_inventory()[0]["manufacturer"] == "Cipla Ltd"
    assert store.get_lot_trace(lot["lot_id"])["origin_document"]["company_name"] == "Cipla Ltd"
    assert store.get_meta()["products"][0]["manufacturer"] == "Cipla Ltd"


def test_settings(store):
    settings = store.update_settings({"business_name": " My Shop ", "business_phone": "1", "unknown": "x", "payment_footer": None})
    assert settings["business_name"] == "My Shop" and "unknown" not in settings and settings["payment_footer"]
    for wrong in ({"business_name": " "}, {"business_gstin": "abc"}):
        with pytest.raises(InvalidInput):
            store.update_settings(wrong)


# ---------- Dashboard ----------

def test_dashboard_figures(store, monkeypatch):
    monkeypatch.setattr("app.clock.today", lambda: date(2026, 12, 20))
    lot = add_stock(store, "Dolo", qty=20)
    add_stock(store, "Soon", qty=5, expiry_date="01/2027")
    add_stock(store, "Gone", qty=5, expiry_date="10/2026")
    sell(store, lot, 2, gst_pct=0, bill_date="2026-11-10", party="Dr Rao")
    paid = sell(store, lot, 4, gst_pct=0, bill_date="2026-12-10", amount_paid=60)
    give_back(store, paid, 1)
    store.void_sale_bill(sell(store, lot, 1, bill_date="2026-12-11")["bill_id"], "x")
    data = store.get_analytics()
    summary = data["summary"]
    assert [(row["month"], row["sale"], row["due"], row["cumulative_sale"]) for row in data["monthly"]] == [("2026-11", 30, 30, 30), ("2026-12", 45, 0, 75)]
    assert (summary["current_month_sale"], summary["current_month_paid"], summary["cumulative_due"], summary["refund_due"]) == (45, 60, 30, 15)
    assert [(row["product_name"], row["bucket"]) for row in data["expiring"]] == [("Gone", "EXPIRED"), ("Soon", "SOON")]
    assert [(row["product_name"], row["status"]) for row in data["low_stock"]] == [("Gone", "OUT"), ("Soon", "LOW")]
    assert [(row["party_name"], row["due"], row["oldest_days"]) for row in data["top_due_parties"]] == [("Dr Rao", 30, 40)]
    assert (summary["sellable_stock_value"], summary["expired_stock_value"]) == (200, 50)


def test_months_without_sales_are_part_of_the_chart(store, monkeypatch):
    monkeypatch.setattr("app.clock.today", lambda: date(2027, 2, 5))
    lot = add_stock(store)
    for day in ("2026-10-03", "2026-12-20"):
        sell(store, lot, 1, gst_pct=0, bill_date=day)
    mistyped = store._state["sale_bills"][str(sell(store, lot, 1, gst_pct=0)["bill_id"])]
    mistyped.update(bill_date="0202-12-01", created_at="2027-02-05T06:00:00Z")  # older versions accepted any date
    rows = store.get_analytics()["monthly"]
    assert [(row["month"], row["sale"]) for row in rows] == [("2026-10", 15), ("2026-11", 0), ("2026-12", 15), ("2027-01", 0), ("2027-02", 15)]
    assert [row["cumulative_sale"] for row in rows] == [15, 15, 30, 30, 45]
    assert [row["month"] for row in store.get_analytics(months=2)["monthly"]] == ["2027-01", "2027-02"]


def test_dashboard_of_an_empty_shop(store):
    assert store.get_analytics()["summary"]["total_bills"] == 0


def test_ai_usage_is_summed_up_without_growing_forever(store):
    for _ in range(620):
        store.log_ai_usage("gemini", "flash", "OK", 10, 5)
    store.log_ai_usage("openai", "mini", "ERROR", 0, 0, 0.002, "no\x00answer")
    totals = store.get_ai_spend_summary()
    assert totals["by_provider"]["gemini"]["calls"] == 620 and totals["by_provider"]["gemini"]["input_tokens"] == 6200
    assert totals["openai_spent_usd"] == 0.002 and totals["by_provider"]["openai"]["error_calls"] == 1
    assert len(store._state["ai_usage_log"]) <= 500
