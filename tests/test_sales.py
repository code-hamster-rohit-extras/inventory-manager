"""Estimated bills: money, stock and corrections."""
from __future__ import annotations

import pytest

from app.errors import Conflict, InvalidInput, NotFound

from .helpers import add_stock, give_back, sell


@pytest.fixture
def lot(store):
    return add_stock(store, qty=100)


def test_bill_adds_up_and_takes_stock(store, lot):
    bill = sell(store, lot, 7, ptr=15.15, bonus_pct=10, discount_pct=2.5, gst_pct=12)
    item = bill["items"][0]
    assert (item["gross"], item["bonus_amount"], item["discount_amount"], item["tax_amount"], item["line_total"]) == (106.05, 10.61, 2.39, 11.17, 104.22)
    assert bill["net_total"] == 104.22 == bill["balance_due"]
    assert bill["bill_number"].startswith("EB-") and bill["bill_number"].endswith("-0001")
    assert store.available(lot["lot_id"]) == 93


@pytest.mark.parametrize(("line", "message"), [
    ({"qty": 0}, "Enter a quantity"), ({"qty": -5}, "cannot be negative"), ({"qty": 101}, "Only 100"), ({"qty": "x"}, "must be a number"),
    ({"qty": 1, "ptr": 25}, "DPCO"), ({"qty": 1, "ptr": -1}, "cannot be negative"), ({"qty": 1, "discount_pct": 101}, "between 0 and 100"),
    ({"qty": 1, "gst_pct": 500}, "between 0 and 100"), ({"qty": 1, "bonus_pct": -1}, "cannot be negative"), ({"qty": float("nan")}, "normal number"),
])
def test_impossible_lines_are_refused(store, lot, line, message):
    with pytest.raises(InvalidInput, match=message):
        store.create_sale_bill({"stockist_id": lot["stockist_id"], "party_name": "Dr Rao", "items": [{"lot_id": lot["lot_id"], **line}]})
    assert store.available(lot["lot_id"]) == 100
    assert store.list_sale_bills()["bills"] == []


def test_two_lines_of_one_batch_cannot_exceed_its_stock(store, lot):
    lines = [{"lot_id": lot["lot_id"], "qty": 60}, {"lot_id": lot["lot_id"], "qty": 60}]
    with pytest.raises(InvalidInput, match="Only 40"):
        store.create_sale_bill({"stockist_id": lot["stockist_id"], "party_name": "Dr Rao", "items": lines})


def test_expired_goods_cannot_be_sold(store):
    old = add_stock(store, "Old Syrup", expiry_date="01/2020")
    with pytest.raises(InvalidInput, match="expired in 2020-01"):
        sell(store, old)


def test_goods_of_another_stockist_cannot_be_mixed_in(store, lot):
    other = add_stock(store, "Other", stockist="Second Stockist")
    with pytest.raises(InvalidInput, match="another stockist"):
        sell(store, {**other, "stockist_id": lot["stockist_id"]})


@pytest.mark.parametrize("payload", [
    {"party_name": ""}, {"items": []}, {"bill_date": "2026-02-31"}, {"tax_mode": "EXPORT"}, {"amount_paid": -5}, {"items": [{"lot_id": 999, "qty": 1}]},
])
def test_incomplete_bills_are_refused(store, lot, payload):
    good = {"stockist_id": lot["stockist_id"], "party_name": "Dr Rao", "items": [{"lot_id": lot["lot_id"], "qty": 1}]}
    with pytest.raises(InvalidInput):
        store.create_sale_bill({**good, **payload})


def test_details_typed_on_a_bill_complete_the_party_but_never_overwrite_it(store, lot):
    sell(store, lot, party="Dr Rao")
    sell(store, lot, party="dr  rao", party_phone="98765", party_clinic="City")
    bill = sell(store, lot, party="Dr Rao", party_phone="11111")
    assert len(store.get_meta()["parties"]) == 1
    assert (bill["party_name"], bill["party_phone"], bill["party_clinic"]) == ("Dr Rao", "98765", "City")


# ---------- Payments ----------

def test_overpayment_needs_a_confirmation(store, lot):
    bill = sell(store, lot, 1, gst_pct=0)
    with pytest.raises(Conflict) as problem:
        store.record_bill_payment(bill["bill_id"], 150)
    assert problem.value.code == "excess_payment" and problem.value.details == {"due": 15.0}
    paid = store.record_bill_payment(bill["bill_id"], 150, allow_excess=True)
    assert (paid["payment_status"], paid["balance_due"], paid["refund_due"]) == ("PAID", 0, 135)
    assert store.record_refund(bill["bill_id"], 135)["refund_due"] == 0


def test_payments_and_reversal(store, lot):
    bill = sell(store, lot, 10, gst_pct=0, amount_paid=50, payment_method="UPI", payment_reference="ref 1")
    assert (bill["payment_status"], bill["amount_paid"], bill["balance_due"]) == ("PARTIAL", 50, 100)
    bill = store.record_bill_payment(bill["bill_id"], 100, "2026-12-20", "Cheque", "000123")
    assert bill["payment_status"] == "PAID"
    first = bill["payments"][0]["payment_id"]
    bill = store.reverse_bill_payment(bill["bill_id"], first, "bounced")
    assert (bill["amount_paid"], bill["payment_status"]) == (100, "PARTIAL")
    assert [row["running_paid"] for row in bill["payments"]] == [50, 150, 100]
    with pytest.raises(Conflict, match="already been reversed"):
        store.reverse_bill_payment(bill["bill_id"], first, "again")
    with pytest.raises(InvalidInput, match="itself a reversal"):
        store.reverse_bill_payment(bill["bill_id"], bill["payments"][-1]["payment_id"], "undo")


@pytest.mark.parametrize("amount", [0, -10, None, "", "abc", float("inf")])
def test_payment_without_an_amount(store, lot, amount):
    bill = sell(store, lot)
    with pytest.raises(InvalidInput):
        store.record_bill_payment(bill["bill_id"], amount)


# ---------- Editing ----------

def test_edit_moves_stock_and_keeps_a_log(store, lot):
    other = add_stock(store, "Second", qty=10)
    bill = sell(store, lot, 5, gst_pct=0)
    lines = [{"lot_id": lot["lot_id"], "qty": 3, "gst_pct": 0}, {"lot_id": other["lot_id"], "qty": 2, "gst_pct": 0}]
    edited = store.modify_sale_bill(bill["bill_id"], {"reason": "wrong quantity", "items": lines, "party_name": "Dr Sen", "tax_mode": "INTER"})
    assert (edited["bill_number"], edited["net_total"], edited["party_name"], edited["tax_mode"], edited["revision_no"]) == (bill["bill_number"], 75, "Dr Sen", "INTER", 2)
    assert store.available(lot["lot_id"]) == 97 and store.available(other["lot_id"]) == 8
    changes = " | ".join(edited["modification_log"][0]["changes"])
    assert "Party: Dr Sharma -> Dr Sen" in changes and "Net total: Rs. 75.00" not in changes and "Added: Second" in changes


def test_edit_can_use_all_units_that_were_on_the_bill(store, lot):
    bill = sell(store, lot, 100)
    edited = store.modify_sale_bill(bill["bill_id"], {"reason": "price", "items": [{"lot_id": lot["lot_id"], "qty": 100, "ptr": 14}]})
    assert edited["items"][0]["ptr"] == 14 and store.available(lot["lot_id"]) == 0


def test_edit_of_a_bill_that_changed_meanwhile_is_refused(store, lot):
    bill = sell(store, lot, 5)
    line = [{"lot_id": lot["lot_id"], "qty": 4}]
    store.modify_sale_bill(bill["bill_id"], {"reason": "a", "items": line, "expected_revision_no": 1})
    with pytest.raises(Conflict) as problem:
        store.modify_sale_bill(bill["bill_id"], {"reason": "b", "items": line, "expected_revision_no": 1})
    assert problem.value.code == "bill_changed"


def test_batch_that_expired_after_the_sale_can_stay_on_an_edited_bill(store, lot, monkeypatch):
    from datetime import date

    bill = sell(store, lot, 5)
    monkeypatch.setattr("app.clock.today", lambda: date(2031, 2, 1))
    edited = store.modify_sale_bill(bill["bill_id"], {"reason": "quantity", "items": [{"lot_id": lot["lot_id"], "qty": 4}]})
    assert edited["items"][0]["qty"] == 4
    with pytest.raises(InvalidInput, match="expired"):
        sell(store, lot, 1, bill_date="2031-02-01")


# ---------- Returns and voiding ----------

def test_return_credits_the_price_paid(store, lot):
    bill = sell(store, lot, 3, ptr=10, gst_pct=0, discount_pct=3.33)  # 29.00
    credits = []
    for _ in range(3):
        bill = give_back(store, bill, 1)
        credits.append(bill["credit_notes"][-1]["amount"])
    assert sum(credits) == pytest.approx(bill["net_total"]) and bill["balance_due"] == 0
    assert [note["cn_number"][-4:] for note in bill["credit_notes"]] == ["0001", "0002", "0003"]
    assert store.available(lot["lot_id"]) == 100
    with pytest.raises(InvalidInput, match="only 0 can still be returned"):
        give_back(store, bill, 1)


def test_damaged_return_does_not_go_back_on_the_shelf(store, lot):
    bill = give_back(store, sell(store, lot, 10), 4, "DAMAGED")
    assert store.available(lot["lot_id"]) == 90
    assert bill["items"][0]["returnable_qty"] == 6
    assert store.get_analytics()["summary"]["write_off_qty"] == 4


@pytest.mark.parametrize("condition", ["SALEABLE", "DAMAGED"])
def test_void_after_a_return_restores_only_what_the_party_still_had(store, lot, condition):
    bill = give_back(store, sell(store, lot, 10), 3, condition)
    void = store.void_sale_bill(bill["bill_id"], "wrong party", actor="Asha")
    assert store.available(lot["lot_id"]) == (100 if condition == "SALEABLE" else 97)
    assert (void["payment_status"], void["balance_due"]) == ("VOID", 0)
    assert "by Asha" in void["void_reason"]


def test_paid_bill_that_is_voided_shows_the_refund(store, lot):
    bill = sell(store, lot, 10, gst_pct=0, amount_paid=150)
    assert store.void_sale_bill(bill["bill_id"], "cancelled")["refund_due"] == 150
    assert store.list_sale_bills(status="REFUND_DUE")["summary"]["total_refund_due"] == 150
    store.record_refund(bill["bill_id"], 100)
    with pytest.raises(InvalidInput, match=r"Only Rs. 50.00"):
        store.record_refund(bill["bill_id"], 100)


def test_voided_bill_cannot_be_worked_with(store, lot):
    bill = store.void_sale_bill(sell(store, lot)["bill_id"], "mistake")
    line = [{"lot_id": lot["lot_id"], "qty": 1}]
    for action in (
        lambda: store.void_sale_bill(bill["bill_id"], "again"), lambda: store.record_bill_payment(bill["bill_id"], 1),
        lambda: give_back(store, bill, 1), lambda: store.modify_sale_bill(bill["bill_id"], {"reason": "x", "items": line}),
    ):
        with pytest.raises(Conflict) as problem:
            action()
        assert problem.value.code == "bill_void"


def test_bill_with_a_credit_note_cannot_be_edited(store, lot):
    bill = give_back(store, sell(store, lot, 2), 1)
    with pytest.raises(Conflict) as problem:
        store.modify_sale_bill(bill["bill_id"], {"reason": "x", "items": [{"lot_id": lot["lot_id"], "qty": 1}]})
    assert problem.value.code == "has_credit_note"


def test_reasons_are_required(store, lot):
    bill = sell(store, lot, 2, amount_paid=1)
    for action in (
        lambda: store.void_sale_bill(bill["bill_id"], "  "), lambda: store.modify_sale_bill(bill["bill_id"], {"items": []}),
        lambda: store.create_sale_return(bill["bill_id"], [], ""), lambda: store.reverse_bill_payment(bill["bill_id"], 1, ""),
    ):
        with pytest.raises(InvalidInput, match="Enter why"):
            action()


def test_unknown_bill(store):
    with pytest.raises(NotFound):
        store.get_sale_bill(12345)


# ---------- Register ----------

def test_register_filters_and_totals(store, lot):
    first = sell(store, lot, 1, party="Dr Rao", gst_pct=0, bill_date="2026-11-30")
    second = sell(store, lot, 2, party="Apollo Clinic", gst_pct=0, bill_date="2026-12-10", amount_paid=30)
    third = sell(store, lot, 3, party="Dr Rao", gst_pct=0, bill_date="2026-12-11")
    store.void_sale_bill(third["bill_id"], "x")

    def numbers(**filters):
        return [bill["bill_id"] for bill in store.list_sale_bills(**filters)["bills"]]

    assert numbers() == [third["bill_id"], second["bill_id"], first["bill_id"]]
    assert numbers(search="rao") == [third["bill_id"], first["bill_id"]]
    assert numbers(search="0002 apollo") == [second["bill_id"]]
    assert numbers(status="DUE") == [first["bill_id"]] and numbers(status="PAID") == [second["bill_id"]] and numbers(status="VOID") == [third["bill_id"]]
    assert numbers(date_from="2026-12-01", date_to="2026-12-10") == [second["bill_id"]]
    page = store.list_sale_bills(limit=1, offset=1)
    assert [bill["bill_id"] for bill in page["bills"]] == [second["bill_id"]]
    assert page["summary"] == {"count": 3, "void_count": 1, "total_billed": 45, "total_paid": 30, "total_due": 15, "total_refund_due": 0}
