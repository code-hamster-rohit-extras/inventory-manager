"""Several servers and devices working on one workspace in Google Drive."""
from __future__ import annotations

import json

import pytest
import requests

from app.errors import Conflict, SignInRequired, StoreUnavailable
from app.store import InventoryStore

from .helpers import add_stock, give_back, sell, without_volatile


def is_event_upload(call):
    return call.is_upload and call.name[:8].isdigit()


def is_snapshot_upload(call):
    return call.is_upload and call.name == "state.json"


def meanwhile(google, action):
    """Run ``action`` just before the next event is stored: another server is a moment faster."""
    google.before(is_event_upload, action)


def assert_same_everywhere(server, *stores):
    fresh = server("fresh")
    for store in stores:
        store.sync_now()
        assert without_volatile(store) == without_volatile(fresh)
    return fresh


# ---------- Outages ----------

def test_outage_at_start_is_reported_instead_of_showing_an_empty_shop(server, google):
    a = server("A")
    lot = add_stock(a)
    a.sync_now(compact=True)
    google.fail(lambda call: True, 503)
    b = server("B", ready=False)
    with pytest.raises(StoreUnavailable):
        b.ensure_ready()
    with pytest.raises(StoreUnavailable):
        b.sync_now(compact=True)
    google.recover()
    b.ensure_ready()
    assert b.available(lot["lot_id"]) == 100
    assert len(google.state()["stock_lots"]) == 1


@pytest.mark.parametrize("problem", [500, 503, 429, requests.ConnectionError, requests.Timeout])
def test_failed_save_changes_nothing_and_can_be_repeated(server, google, problem):
    a = server("A")
    lot = add_stock(a)
    google.fail(is_event_upload, problem)
    with pytest.raises(StoreUnavailable):
        sell(a, lot, 5)
    assert a.available(lot["lot_id"]) == 100
    assert a.list_sale_bills()["summary"]["count"] == 0
    google.recover()
    sell(a, lot, 5)
    fresh = assert_same_everywhere(server, a)
    assert fresh.available(lot["lot_id"]) == 95


def test_short_hiccup_is_not_noticed_by_the_user(server, google):
    a = server("A")
    google.fail(is_event_upload, 503, times=2)
    lot = add_stock(a)
    assert server("B").available(lot["lot_id"]) == 100


def test_retry_after_a_lost_answer_does_not_save_twice(server, google, monkeypatch):
    a = server("A")
    lot = add_stock(a)
    original, answers = google._handle, []

    def lose_the_answer(call):
        answer = original(call)
        if is_event_upload(call):
            answers.append(answer)
            raise requests.ReadTimeout("the event is stored, but nobody hears about it")
        return answer

    monkeypatch.setattr(google, "_handle", lose_the_answer)
    request = {"stockist_id": lot["stockist_id"], "party_name": "Dr Rao", "items": [{"lot_id": lot["lot_id"], "qty": 4}]}
    with pytest.raises(StoreUnavailable):
        a.create_sale_bill(request, request_id="tap-1")
    monkeypatch.setattr(google, "_handle", original)
    assert len(answers) > 1  # the client itself had already repeated the upload
    bill = server("B").create_sale_bill(request, request_id="tap-1")
    assert bill["bill_number"].endswith("-0001")
    fresh = assert_same_everywhere(server, a)
    assert fresh.list_sale_bills()["summary"]["count"] == 1
    assert fresh.available(lot["lot_id"]) == 96


def test_expired_google_sign_in_asks_to_sign_in_again(server, google):
    google.tokens_valid = False
    with pytest.raises(SignInRequired, match="Sign in"):
        server("A")


def test_expired_access_token_is_renewed(server, google):
    a = server("A")
    google.fail(lambda call: call.is_list, 401, times=1)
    add_stock(a)
    google.fail(lambda call: call.is_list, 401)
    with pytest.raises(SignInRequired):
        add_stock(a)


def test_full_drive_is_explained(server, google):
    a = server("A")
    google.fail(is_event_upload, 403, reason="storageQuotaExceeded")
    with pytest.raises(StoreUnavailable, match="full"):
        add_stock(a)


# ---------- Simultaneous changes ----------

def test_two_servers_selling_at_once_keep_both_bills(server, google):
    a = server("A")
    lot = add_stock(a)
    b = server("B")
    meanwhile(google, lambda: sell(a, lot, 5, party="Dr A"))
    second = sell(b, lot, 7, party="Dr B")
    fresh = assert_same_everywhere(server, a, b)
    bills = {bill["party_name"]: bill["bill_number"] for bill in fresh.list_sale_bills()["bills"]}
    assert set(bills) == {"Dr A", "Dr B"} and len(set(bills.values())) == 2
    assert bills["Dr B"] == second["bill_number"], "the number shown to the user is final"
    assert fresh.available(lot["lot_id"]) == 88


def test_renumbered_bill_is_consistent(server, google):
    a = server("A")
    lot = add_stock(a)
    b = server("B")
    meanwhile(google, lambda: sell(a, lot, 1, party="Dr A"))
    bill = sell(b, lot, 1, party="Dr B")
    assert bill["bill_number"].endswith("-0002") and bill["renumbered_from"].endswith("-0001")
    assert bill["bill_number"] in bill["pdf_rel_path"]
    reasons = [move["reason"] for move in b.get_lot_trace(lot["lot_id"])["movements"] if move["sale_bill_id"] == bill["bill_id"]]
    assert reasons == [f"Sold on {bill['bill_number']}"]
    assert sell(b, lot, 1)["bill_number"].endswith("-0003")


def test_double_tap_handled_by_two_servers_saves_once(server, google):
    a = server("A")
    lot = add_stock(a)
    b = server("B")
    request = {"stockist_id": lot["stockist_id"], "party_name": "Dr Rao", "items": [{"lot_id": lot["lot_id"], "qty": 4}]}
    first = []
    meanwhile(google, lambda: first.append(a.create_sale_bill(request, request_id="tap-1")))
    second = b.create_sale_bill(request, request_id="tap-1")
    assert second["bill_id"] == first[0]["bill_id"]
    assert assert_same_everywhere(server, a, b).available(lot["lot_id"]) == 96


def test_same_party_and_product_added_twice_become_one(server, google):
    a = server("A")
    lot = add_stock(a)
    b = server("B")
    meanwhile(google, lambda: sell(a, lot, 1, party="Dr Rao", party_phone="9000000001"))
    bill = sell(b, lot, 1, party="dr  rao", party_clinic="Rao Clinic")
    meanwhile(google, lambda: add_stock(a, "Azithral 500", 10))
    add_stock(b, "azithral 500", 20, hsn_code="3004")
    fresh = assert_same_everywhere(server, a, b)
    meta = fresh.get_meta()
    assert [(party["name"], party["phone"], party["clinic_name"]) for party in meta["parties"]] == [("Dr Rao", "9000000001", "Rao Clinic")]
    assert [product["canonical_name"] for product in meta["products"]] == ["Azithral 500", "Paracetamol 650"]
    assert fresh.list_sale_bills(party_id=meta["parties"][0]["party_id"])["summary"]["count"] == 2
    assert [group["total_available_qty"] for group in fresh.list_grouped_inventory()] == [30, 98]
    # The id that the second user got still leads to the merged party.
    saved = b.save_contact("parties", "Dr Rao", {"gstin": "27ABCDE1234F1Z5"}, record_id=meta["parties"][0]["party_id"])
    assert saved["party_id"] == b.get_sale_bill(bill["bill_id"])["party_id"]


def test_void_and_return_at_once_restore_stock_once(server, google):
    a = server("A")
    lot = add_stock(a)
    bill = sell(a, lot, 10)
    b = server("B")
    meanwhile(google, lambda: give_back(a, bill, 4))
    b.void_sale_bill(bill["bill_id"], "mistake")
    assert assert_same_everywhere(server, a, b).available(lot["lot_id"]) == 100


def test_return_loses_against_a_simultaneous_void(server, google):
    a = server("A")
    lot = add_stock(a)
    bill = sell(a, lot, 10)
    b = server("B")
    meanwhile(google, lambda: a.void_sale_bill(bill["bill_id"], "mistake"))
    with pytest.raises(Conflict, match="same moment"):
        give_back(b, bill, 4)
    assert assert_same_everywhere(server, a, b).available(lot["lot_id"]) == 100


def test_same_return_entered_twice_is_limited_to_what_was_sold(server, google):
    a = server("A")
    lot = add_stock(a)
    bill = sell(a, lot, 10)
    b = server("B")
    meanwhile(google, lambda: give_back(a, bill, 7))
    result = give_back(b, bill, 7)
    assert [note["items"][0]["qty"] for note in result["credit_notes"]] == [7, 3]
    assert len({note["cn_number"] for note in result["credit_notes"]}) == 2
    assert result["balance_due"] == 0 and result["credit_total"] == bill["net_total"]
    assert assert_same_everywhere(server, a, b).available(lot["lot_id"]) == 100


def test_edit_keeps_a_simultaneous_payment(server, google):
    a = server("A")
    lot = add_stock(a)
    bill = sell(a, lot, 10)
    b = server("B")
    meanwhile(google, lambda: a.record_bill_payment(bill["bill_id"], 50))
    b.modify_sale_bill(bill["bill_id"], {"reason": "less", "items": [{"lot_id": lot["lot_id"], "qty": 8}]})
    fresh = assert_same_everywhere(server, a, b)
    result = fresh.get_sale_bill(bill["bill_id"])
    assert (result["amount_paid"], result["items"][0]["qty"], result["revision_no"]) == (50, 8, 2)
    assert fresh.available(lot["lot_id"]) == 92


def test_two_simultaneous_edits_leave_correct_stock(server, google):
    a = server("A")
    lot = add_stock(a)
    bill = sell(a, lot, 10)
    b = server("B")
    meanwhile(google, lambda: a.modify_sale_bill(bill["bill_id"], {"reason": "one", "items": [{"lot_id": lot["lot_id"], "qty": 3}]}))
    b.modify_sale_bill(bill["bill_id"], {"reason": "two", "items": [{"lot_id": lot["lot_id"], "qty": 6}]})
    fresh = assert_same_everywhere(server, a, b)
    result = fresh.get_sale_bill(bill["bill_id"])
    assert result["items"][0]["qty"] == 6 and fresh.available(lot["lot_id"]) == 94
    assert [entry["reason"] for entry in result["modification_log"]] == ["one", "two"]


def test_payment_is_not_reversed_twice(server, google):
    a = server("A")
    bill = sell(a, add_stock(a), 10)
    payment = a.record_bill_payment(bill["bill_id"], 50)["payments"][0]
    b = server("B")
    meanwhile(google, lambda: a.reverse_bill_payment(bill["bill_id"], payment["payment_id"], "wrong bill"))
    with pytest.raises(Conflict):
        b.reverse_bill_payment(bill["bill_id"], payment["payment_id"], "wrong bill")
    assert assert_same_everywhere(server, a, b).get_sale_bill(bill["bill_id"])["amount_paid"] == 0


def test_party_used_at_the_same_moment_is_not_deleted(server, google):
    a = server("A")
    lot = add_stock(a)
    party = a.save_contact("parties", "Dr Rao", {})
    b = server("B")
    meanwhile(google, lambda: sell(a, lot, 1, party="Dr Rao"))
    with pytest.raises(Conflict):
        b.delete_record("parties", party["party_id"])
    assert assert_same_everywhere(server, a, b).list_sale_bills()["bills"][0]["party_name"] == "Dr Rao"


def test_different_fields_of_a_lot_edited_at_once(server, google):
    a = server("A")
    lot = add_stock(a)
    b = server("B")
    meanwhile(google, lambda: a.modify_lot(lot["lot_id"], {"rack_location": "A-1"}))
    b.modify_lot(lot["lot_id"], {"mrp": 22, "available_qty": 90, "expected_available_qty": 100})
    result = assert_same_everywhere(server, a, b).get_lot_trace(lot["lot_id"])["lot"]
    assert (result["rack_location"], result["mrp"], result["available_qty"]) == ("A-1", 22, 90)
    assert len(result["modification_log"]) == 2


def test_write_off_takes_only_what_is_left(server, google):
    a = server("A")
    lot = add_stock(a)
    b = server("B")
    meanwhile(google, lambda: sell(a, lot, 30))
    b.write_off_lot(lot["lot_id"], None, "DAMAGED", "water damage")
    fresh = assert_same_everywhere(server, a, b)
    assert fresh.available(lot["lot_id"]) == 0
    assert fresh.get_analytics()["summary"]["write_off_qty"] == 70


def test_last_units_sold_twice_are_shown_as_oversold(server, google):
    a = server("A")
    lot = add_stock(a, qty=10)
    b = server("B")
    meanwhile(google, lambda: sell(a, lot, 8, party="Dr A"))
    sell(b, lot, 8, party="Dr B")
    fresh = assert_same_everywhere(server, a, b)
    assert fresh.list_grouped_inventory()[0]["lots"][0]["available_qty"] == -6
    assert fresh.list_grouped_inventory(exclude_expired=True) == []
    assert fresh.get_analytics()["summary"]["oversold_count"] == 1


# ---------- Staying up to date ----------

def test_running_server_sees_changes_that_were_already_tidied_up(server, google):
    a = server("A")
    lot = add_stock(a)
    b = server("B")
    sell(a, lot, 40)
    a.sync_now(compact=True)
    b._checked_at = 0
    b.ensure_ready(check_remote=True)
    assert b.available(lot["lot_id"]) == 60


def test_user_always_sees_what_they_just_saved(server):
    a = server("A")
    lot = add_stock(a)
    b = server("B")
    sell(a, lot, 40)
    b.ensure_ready(min_event=a.last_event_id)  # B would not look for changes for another while
    assert b.available(lot["lot_id"]) == 60


def test_unknown_version_does_not_slow_down_every_request(server, google):
    a = server("A")
    a.ensure_ready(min_event="0123456789ab")
    calls = len(google.calls)
    a.ensure_ready(min_event="0123456789ab")
    assert len(google.calls) == calls


def test_ai_log_does_not_hide_other_changes(server):
    a, b = server("A"), server("B")
    a.log_ai_usage("gemini", "flash", "OK", 10, 20)
    add_stock(b, "From B")
    a.log_ai_usage("gemini", "flash", "ERROR")
    fresh = assert_same_everywhere(server, a, b)
    assert [group["canonical_name"] for group in fresh.list_grouped_inventory()] == ["From B"]
    assert fresh.get_ai_spend_summary()["by_provider"]["gemini"]["calls"] == 2


def test_listing_delay_loses_nothing(server, google):
    a, b = server("A"), server("B")
    lot = add_stock(a)
    b.sync_now()
    google.max_lag = 12
    for number in range(12):
        sell(a if number % 2 else b, lot, 1, party=f"Dr {number}")
    google.max_lag = 0
    google.calls += [None] * 20  # time passes and everything becomes visible
    fresh = assert_same_everywhere(server, a, b)
    bills = fresh.list_sale_bills()["bills"]
    assert len(bills) == 12 == len({bill["bill_number"] for bill in bills})
    assert fresh.available(lot["lot_id"]) == 88


# ---------- Snapshots, clean-up and backups ----------

def test_old_events_are_deleted_only_after_a_while(server, google):
    a = server("A")
    lot = add_stock(a)
    sell(a, lot, 1)
    a.sync_now(compact=True)
    assert len(google.in_folder("_system/events")) == 2
    google.advance(hours=49)
    sell(a, lot, 1)
    a.sync_now(compact=True)
    assert len(google.in_folder("_system/events")) == 1
    assert_same_everywhere(server, a)


def test_server_with_an_old_snapshot_cannot_undo_newer_changes(server, google):
    a, b = server("A"), server("B")
    lot = add_stock(a)

    def newer_change_and_snapshot():
        sell(b, lot, 5)
        b.sync_now(compact=True)

    google.before(is_snapshot_upload, newer_change_and_snapshot)
    a.sync_now(compact=True)  # overwrites B's newer snapshot with one that lacks the sale
    assert server("C").available(lot["lot_id"]) == 95
    assert_same_everywhere(server, a, b)


def test_snapshots_are_written_automatically(server, google):
    a = server("A")
    lot = add_stock(a)
    for _ in range(16):
        sell(a, lot, 1)
    assert len(google.state()["sale_bills"]) >= 14
    assert_same_everywhere(server, a)


def test_failing_snapshot_does_not_disturb_the_user(server, google):
    a = server("A")
    lot = add_stock(a)
    google.fail(is_snapshot_upload, 500)
    for _ in range(20):
        sell(a, lot, 1)
    google.recover()
    assert_same_everywhere(server, a)


def test_daily_backup_replaces_a_damaged_or_missing_snapshot(server, google):
    a = server("A")
    lot = add_stock(a)
    a.sync_now(compact=True)
    sell(a, lot, 5)
    assert len(google.in_folder("_system/backups")) == 1
    file = google.named("state.json")[0]
    file["content"] = file["content"][:100]
    assert server("B").available(lot["lot_id"]) == 95
    del google.files[file["id"]]
    c = server("C")
    assert c.available(lot["lot_id"]) == 95
    c.sync_now(compact=True)
    assert_same_everywhere(server, c)


def test_backups_are_limited_in_number(server, google, monkeypatch):
    a = server("A")
    for day in range(1, 21):
        monkeypatch.setattr("app.store.engine.clock.today", lambda day=day: __import__("datetime").date(2027, 1, day))
        a.log_ai_usage("gemini", "flash", "OK")
        a.sync_now(compact=True)
    names = [file["name"] for file in google.in_folder("_system/backups")]
    assert len(names) == 14 and names[-1] == "state_2027-01-20.json"


def test_deleted_folder_is_explained_and_nothing_is_lost(server, google):
    a = server("A")
    lot = add_stock(a)
    a.sync_now(compact=True)
    google.folder("")["trashed"] = True
    with pytest.raises(StoreUnavailable, match="Trash"):
        sell(a, lot, 1)
    with pytest.raises(StoreUnavailable, match="Trash"):
        server("B")
    google.folder("")["trashed"] = False
    sell(a, lot, 1)
    assert server("C").available(lot["lot_id"]) == 99


@pytest.mark.parametrize("path", ["_system", "_system/events"])
def test_deleted_system_folder_is_noticed(server, google, path):
    a = server("A")
    lot = add_stock(a)
    a.sync_now(compact=True)
    google.advance(hours=72)
    sell(a, lot, 1)
    a.sync_now(compact=True)
    google.folder(path)["trashed"] = True
    with pytest.raises(StoreUnavailable, match="Trash"):
        sell(a, lot, 1)
    google.folder(path)["trashed"] = False
    sell(a, lot, 1)
    assert assert_same_everywhere(server, a).available(lot["lot_id"]) == 98


def test_snapshot_deleted_by_hand_is_written_again(server, google):
    a = server("A")
    lot = add_stock(a)
    a.sync_now(compact=True)
    del google.files[google.named("state.json")[0]["id"]]
    sell(a, lot, 1)
    assert assert_same_everywhere(server, a).available(lot["lot_id"]) == 99


def test_unreadable_event_is_skipped_reported_and_kept(server, google):
    a = server("A")
    lot = add_stock(a)
    sell(a, lot, 1)
    google.in_folder("_system/events")[1]["content"] = b"\x00\x00 not json"
    b = server("B")
    assert b.available(lot["lot_id"]) == 100
    assert b.get_sync_status()["unusable_events"] == 1
    b.sync_now(compact=True)
    google.advance(hours=100)
    b.log_ai_usage("gemini", "flash", "OK")
    b.sync_now(compact=True)
    assert any(file["content"].startswith(b"\x00") for file in google.in_folder("_system/events"))


def test_two_servers_opening_a_new_workspace_share_one_folder(server, google):
    google.before(lambda call: call.method == "POST" and not call.is_upload and "/files" in call.path, lambda: server("B"))
    a = server("A")
    lot = add_stock(a)
    assert server("C").available(lot["lot_id"]) == 100
    names = [file["name"] for file in google.files.values() if file["mimeType"].endswith("folder")]
    assert sorted(names) == sorted(set(names))


# ---------- Own computer: works without a connection ----------

def test_own_computer_works_offline_and_catches_up(server, google):
    pc, web = server("PC", write_through=False), server("web")
    lot = add_stock(pc)
    pc.sync_now()
    google.fail(lambda call: True, requests.ConnectionError)
    sell(pc, lot, 10, party="Dr PC")
    with pytest.raises(StoreUnavailable):
        pc.sync_now()
    assert pc.get_sync_status()["status"] == "error"
    pc = server("PC", write_through=False)  # restarted without a connection
    assert pc.available(lot["lot_id"]) == 90
    google.recover()
    web.sync_now()
    sell(web, lot, 5, party="Dr Web")
    pc.sync_now()
    fresh = assert_same_everywhere(server, pc, web)
    assert fresh.available(lot["lot_id"]) == 85
    assert {bill["bill_number"][-4:] for bill in fresh.list_sale_bills()["bills"]} == {"0001", "0002"}


def test_crash_after_upload_does_not_repeat_the_event(server, google, monkeypatch):
    pc = server("PC", write_through=False)
    lot = add_stock(pc)
    monkeypatch.setattr(pc.disk, "remove_events", lambda ids: None)  # the program dies before it tidies up
    pc.sync_now()
    pc = server("PC", write_through=False)
    pc.sync_now()
    assert pc.available(lot["lot_id"]) == 100
    assert len(google.in_folder("_system/events")) == 1
    assert not pc.disk.journal()


def test_own_computer_picks_up_web_changes_while_it_has_unsent_ones(server, google):
    pc, web = server("PC", write_through=False), server("web")
    lot = add_stock(web)
    pc.sync_now()
    bill = sell(pc, lot, 10)
    pc.record_bill_payment(bill["bill_id"], 20)
    pc.void_sale_bill(bill["bill_id"], "mistake")
    sell(web, lot, 3)
    web.sync_now(compact=True)
    pc.sync_now()
    fresh = assert_same_everywhere(server, pc, web)
    assert fresh.available(lot["lot_id"]) == 97
    assert fresh.get_sale_bill(bill["bill_id"])["refund_due"] == 20


# ---------- This computer only ----------

def test_local_data_survives_a_crash(store, tmp_path):
    lot = add_stock(store)
    for _ in range(45):
        sell(store, lot, 1)
    again = InventoryStore(cache_base_dir=tmp_path / "local")
    again.ensure_ready()
    assert again.available(lot["lot_id"]) == 55
    assert without_volatile(again) == without_volatile(store)


@pytest.mark.parametrize("damage", [b"", b'{"half": ', b"\x00" * 500])
def test_damaged_local_file_is_replaced_by_the_previous_copy(store, tmp_path, damage):
    lot = add_stock(store)
    for _ in range(45):
        sell(store, lot, 1)
    (tmp_path / "local" / "state_cache.json").write_bytes(damage)
    again = InventoryStore(cache_base_dir=tmp_path / "local")
    again.ensure_ready()
    assert again.available(lot["lot_id"]) == 55
    assert without_volatile(again) == without_volatile(store)


def test_damaged_local_file_without_a_copy_is_never_overwritten(tmp_path):
    folder = tmp_path / "local"
    folder.mkdir()
    (folder / "state_cache.json").write_bytes(b"precious but damaged")
    opened = InventoryStore(cache_base_dir=folder)
    for _ in range(2):
        with pytest.raises(StoreUnavailable, match="damaged"):
            add_stock(opened)
    assert (folder / "state_cache.json").read_bytes() == b"precious but damaged"


def test_disk_error_is_reported_and_changes_nothing(store, monkeypatch):
    lot = add_stock(store)

    def full(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("app.store.local.os.fsync", full)
    with pytest.raises(StoreUnavailable, match="No space"):
        sell(store, lot, 1)
    monkeypatch.undo()
    assert store.available(lot["lot_id"]) == 100


def test_file_locked_for_a_moment_by_onedrive(store, monkeypatch):
    import os

    original, failures = os.replace, [PermissionError(13, "in use"), PermissionError(13, "in use")]

    def busy(source, target):
        if failures:
            raise failures.pop()
        original(source, target)

    monkeypatch.setattr("app.store.local.os.replace", busy)
    lot = add_stock(store)
    assert store.available(lot["lot_id"]) == 100 and not failures


# ---------- Backup and restore ----------

def test_restore_goes_back_to_the_backup_on_every_server(server, google):
    a, b = server("A"), server("B")
    lot = add_stock(a)
    first = sell(a, lot, 10)
    backup = json.loads(json.dumps(a.export_backup_data()))
    sell(b, lot, 20)
    counts = a.restore_backup(backup)
    assert counts["sale_bills"] == 1
    fresh = assert_same_everywhere(server, a, b)
    assert fresh.available(lot["lot_id"]) == 90
    assert fresh.get_sale_bill(first["bill_id"])["net_total"] == first["net_total"]
    assert sell(b, lot, 1)["bill_number"].endswith("-0003"), "numbers of bills that were handed out are not reused"
    safety_copy = next(file for file in google.in_folder("_system/backups") if "before_restore" in file["name"])
    assert len(json.loads(safety_copy["content"])["sale_bills"]) == 2


@pytest.mark.parametrize("backup", [None, [], {}, {"counters": {}}, {"counters": {}, "stock_movements": [{"lot_id": 1}]}, {"schema_version": 9, "counters": {}, "stock_movements": []}])
def test_wrong_file_is_not_restored(store, backup):
    lot = add_stock(store)
    with pytest.raises(ValueError):
        store.restore_backup(backup)
    assert store.available(lot["lot_id"]) == 100
