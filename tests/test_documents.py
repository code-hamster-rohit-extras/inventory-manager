"""PDF, HTML and CSV files, also with the strangest contents."""
from __future__ import annotations

import csv
import io

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.documents.bill_pdf import bill_pdf
from app.documents.pdf import day_text, escape, expiry_text
from app.documents.sheets import csv_file
from app.documents.stock_report import stock_html, stock_pdf
from app.domain.values import money_text, qty_text, rupees

from .helpers import add_stock, give_back, sell

HINDI = "डॉ. शर्मा क्लिनिक"


@pytest.mark.parametrize(("value", "text"), [
    (0, "0.00"), (5, "5.00"), (999.5, "999.50"), (1000, "1,000.00"), (99999, "99,999.00"), (100000, "1,00,000.00"), (1234567.5, "12,34,567.50"),
    (123456789, "12,34,56,789.00"), (-1500, "-1,500.00"), (0.005, "0.01"), (None, "0.00"), ("x", "0.00"),
])
def test_amounts_are_grouped_the_indian_way(value, text):
    assert money_text(value) == text and rupees(value) == f"Rs. {text}"


@pytest.mark.parametrize(("value", "text"), [
    (0, "0"), (5.0, "5"), (2.5, "2.5"), (0.125, "0.125"), (1250000, "1250000"), (123456.75, "123456.75"), (-0.0, "0"), (-0.0001, "0"), (10, "10"), (None, "0"),
])
def test_quantities_never_become_exponents(value, text):
    assert qty_text(value) == text


def test_dates_as_people_write_them():
    assert day_text("2026-12-31") == "31-12-2026" and day_text("") == "-" and day_text("<b>") == "&lt;b&gt;"
    assert expiry_text("2027-05", "MAY 27") == "05/2027" and expiry_text("", "MAY 27") == "MAY 27" and expiry_text("") == "-"


def everything(store):
    """A bill that uses all sections of the PDF."""
    store.update_settings({"business_name": f"{HINDI} & <Sons>", "business_address": "Road 1\nPune", "business_phone": "98", "payment_footer": "Thanks"})
    lot = add_stock(store, f"{HINDI} syrup", qty=50, batch_no="B" * 60, hsn_code="3004", pack_size="10x10")
    bill = sell(store, lot, 10, party=HINDI, amount_paid=20, bonus_pct=5, discount_pct=2, notes="Line 1\nLine 2")
    give_back(store, bill, 3, "DAMAGED")
    return store.record_bill_payment(bill["bill_id"], 5, method="Cheque", reference="000123", note=HINDI)


def test_bill_with_all_sections(store):
    bill = everything(store)
    assert bill_pdf(bill, store.get_settings()).startswith(b"%PDF-")
    voided = store.void_sale_bill(bill["bill_id"], HINDI)
    assert [entry["running_due"] for entry in voided["payments"]] == [0, 0], "nothing is owed on a voided bill"
    assert bill_pdf(voided, store.get_settings()).startswith(b"%PDF-")


any_text = st.text(max_size=600)
any_number = st.floats(allow_nan=True, allow_infinity=True) | st.integers() | st.none() | st.text(max_size=5)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(texts=st.lists(any_text, min_size=6, max_size=6), numbers=st.lists(any_number, min_size=3, max_size=3), copies=st.integers(0, 40))
def test_no_content_can_stop_a_bill_from_printing(store, texts, numbers, copies):
    """Old data may contain anything: control characters, tags, half emoji, endless words, broken numbers."""
    if not store.list_sale_bills()["bills"]:
        everything(store)
    bill = store.get_sale_bill(store.list_sale_bills()["bills"][0]["bill_id"])
    name, batch, reason, note, address, party = texts
    bill.update(party_name=party, party_address=address * 10, notes=note * 20, bill_date=batch, net_total=numbers[0], refund_due=numbers[1])
    item = {**bill["items"][0], "product_name_snapshot": name * 5, "batch_no_snapshot": batch, "expiry_snapshot": reason, "qty": numbers[2]}
    bill["items"] = [item] * copies
    returned = {**bill["credit_notes"][0]["items"][0], "product_name": name}
    bill["credit_notes"] = [{**bill["credit_notes"][0], "reason": reason * 5, "items": [returned] * copies}]
    bill["payments"] = [{**bill["payments"][0], "reference": note * 5, "method": party}] * copies
    assert bill_pdf(bill, {"business_name": address, "payment_footer": note}).startswith(b"%PDF-")


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(name=any_text, batch=any_text, copies=st.integers(1, 60))
def test_no_content_can_stop_the_stock_list(store, name, batch, copies):
    if not store.list_grouped_inventory():
        add_stock(store)
    group = store.list_grouped_inventory()[0]
    lot = {**group["lots"][0], "batch_no": batch, "stockist_name": name, "source_bill_no": batch}
    groups = [{**group, "canonical_name": name, "manufacturer": batch, "lots": [lot] * copies}] * 2
    assert stock_pdf(groups, {}, name).startswith(b"%PDF-")
    page = stock_html(groups, {"business_name": name}, batch)
    assert page.count("<section>") == 2 and escape(name) in page


def test_formulas_are_defused_and_numbers_are_not():
    rows = [["=1+1", "+91 98", "-x", "@a", "\tb", -5.5, 0, "ok, \"quoted\"", HINDI]]
    text = csv_file(["h"] * 9, rows).decode("utf-8-sig")
    assert next(iter(list(csv.reader(io.StringIO(text)))[1:])) == ["'=1+1", "'+91 98", "'-x", "'@a", "'\tb", "-5.5", "0", 'ok, "quoted"', HINDI]
