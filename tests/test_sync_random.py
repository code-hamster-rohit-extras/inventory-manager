"""Random work on several servers at once, with outages, lost answers, delays and restarts.

Whatever happens, everybody must end up with the same data, nothing that was confirmed to a user may be
missing, no request may be carried out twice, and stock and money must add up.
"""
from __future__ import annotations

import contextlib
import random
from collections import Counter, defaultdict
from collections.abc import Callable
from typing import Any

import pytest
import requests

from app.errors import AppError, Conflict, StoreUnavailable
from app.gdrive_client import GoogleDriveClient
from app.store import InventoryStore

from .helpers import without_volatile

PRODUCTS = ["Dolo 650", "Azithral 500", "Pan D", "Crocin", "Augmentin"]
PARTIES = ["Dr Rao", "Dr Sen", "Apollo", "City Clinic"]

Send = Callable[[InventoryStore, str], Any]  # one request: may be sent again, and to another server


class NothingToDo(Exception):
    pass


class Simulation:
    def __init__(self, google, folder, seed: int) -> None:
        self.google, self.folder = google, folder
        self.random = random.Random(seed)
        google.random.seed(seed)
        self.stores: dict[str, InventoryStore] = {}
        self.confirmed: dict[str, set[int]] = defaultdict(set)
        self.outcomes: Counter[str] = Counter()
        self.busy: list[InventoryStore] = []  # servers in the middle of a request
        for name in ("web1", "web2", "pc"):
            self.open(name)

    def open(self, name: str) -> None:
        folder = name if name == "pc" else f"{name}-{self.random.random()}"
        store = InventoryStore(
            drive_client=GoogleDriveClient("client", "secret", "refresh-1"), start_worker=False,
            write_through=name != "pc", cache_base_dir=self.folder / folder,
        )
        store.ensure_ready()
        self.stores[name] = store

    # ---------- One random action of one user ----------

    def pick(self, only_web: bool = False) -> InventoryStore:
        free = [store for store in self.stores.values() if store not in self.busy and (store.write_through or not only_web)]
        if not free:
            raise NothingToDo
        return self.random.choice(free)

    def act(self) -> None:
        with contextlib.suppress(NothingToDo):
            self._act()

    def _act(self) -> None:
        store = self.pick()
        action = self.random.choices(
            [self.intake, self.sell, self.give_back, self.void, self.edit_bill, self.pay, self.refund, self.reverse,
             self.edit_lot, self.write_off, self.adjust, self.save_party, self.delete_party, self.ai_call],
            [3, 10, 5, 2, 4, 5, 2, 2, 3, 2, 2, 1, 1, 1],
        )[0]
        send = action(store)
        request_id = f"r{self.random.random()}"
        for attempt in range(3):
            self.busy.append(store)
            try:
                send(store, request_id)
                self.outcomes[f"{action.__name__} ok"] += 1
                return
            except StoreUnavailable:
                self.outcomes["unavailable"] += 1
                if attempt == 2 or self.random.random() < 0.3:
                    return
            except AppError as exc:
                self.outcomes[f"{action.__name__} {type(exc).__name__}"] += 1
                return
            finally:
                self.busy.remove(store)
            if store.write_through:  # the user presses the button again and may reach another server
                store = self.pick(only_web=True)

    def lot(self, store: InventoryStore) -> dict[str, Any]:
        lots = [lot for group in store.list_grouped_inventory() for lot in group["lots"]]
        if not lots:
            raise NothingToDo
        return self.random.choice(lots)

    def bill(self, store: InventoryStore) -> dict[str, Any]:
        bills = store.list_sale_bills(limit=6)["bills"]
        if not bills:
            raise NothingToDo
        return store.get_sale_bill(self.random.choice(bills)["bill_id"])

    def quantity(self, limit: float) -> float:
        return self.random.choice([1, 2, 5, round(self.random.uniform(0.5, max(limit, 1)), 2)])

    def intake(self, _store: InventoryStore) -> Send:
        items = [
            {
                "product_name": self.random.choice(PRODUCTS), "batch_no": self.random.choice("ABC"), "expiry_date": "12/2030",
                "qty": self.random.randint(5, 40), "free_qty": self.random.choice([0, 0, 2]), "purchase_rate": 10.33, "mrp": 21.5,
                "sale_rate": self.random.choice([15.15, 17.77]), "gst_pct": self.random.choice([5, 12, 18]),
            }
            for _ in range(self.random.randint(1, 3))
        ]
        company = self.random.choice(["Cipla", "Micro"])

        def send(store: InventoryStore, request_id: str) -> None:
            payload = {"stockist_name": "Raj Medical", "company_name": company, "items": items, "notes": request_id}
            self.confirmed["source_documents"].add(store.commit_intake(payload, request_id=request_id)["doc_id"])

        return send

    def sell(self, store: InventoryStore) -> Send:
        lots = {(lot := self.lot(store))["lot_id"]: lot for _ in range(self.random.randint(1, 3))}
        items = [
            {
                "lot_id": lot["lot_id"], "qty": self.quantity(lot["available_qty"] / 3),
                "discount_pct": self.random.choice([0, 2.5, 3.33]), "bonus_pct": self.random.choice([0, 10]),
            }
            for lot in lots.values()
        ]
        payload = {
            "stockist_id": lot["stockist_id"], "party_name": self.random.choice(PARTIES), "items": items,
            "amount_paid": self.random.choice([0, 0, 5]), "allow_excess": True,
        }

        def send(store: InventoryStore, request_id: str) -> None:
            bill = store.create_sale_bill({**payload, "notes": request_id}, request_id=request_id)
            self.confirmed["sale_bills"].add(bill["bill_id"])

        return send

    def give_back(self, store: InventoryStore) -> Send:
        bill = self.bill(store)
        items = [
            {
                "sale_item_id": item["sale_item_id"], "qty": self.random.choice([item["returnable_qty"], 1]),
                "condition": self.random.choice(["SALEABLE", "DAMAGED", "EXPIRED"]),
            }
            for item in bill["items"] if self.random.random() < 0.7
        ]
        return lambda store, request_id: store.create_sale_return(bill["bill_id"], items, "unsold", request_id=request_id)

    def void(self, store: InventoryStore) -> Send:
        bill = self.bill(store)
        return lambda store, request_id: store.void_sale_bill(bill["bill_id"], "mistake", request_id=request_id)

    def edit_bill(self, store: InventoryStore) -> Send:
        bill = self.bill(store)
        items = [{"lot_id": item["lot_id"], "qty": self.quantity(item["qty"]), "gst_pct": item["gst_pct"]} for item in bill["items"]]
        payload = {"reason": "correction", "party_name": self.random.choice([*PARTIES, "Dr New"]), "items": items}
        return lambda store, request_id: store.modify_sale_bill(bill["bill_id"], payload, request_id=request_id)

    def pay(self, store: InventoryStore) -> Send:
        bill_id, amount, excess = self.bill(store)["bill_id"], self.quantity(50), self.random.random() < 0.3
        return lambda store, request_id: store.record_bill_payment(
            bill_id, amount, note=request_id, allow_excess=excess, request_id=request_id,
        )

    def refund(self, store: InventoryStore) -> Send:
        bill = self.bill(store)
        amount = bill["refund_due"] or 1
        return lambda store, request_id: store.record_refund(bill["bill_id"], amount, note=request_id, request_id=request_id)

    def reverse(self, store: InventoryStore) -> Send:
        bill = self.bill(store)
        if not bill["payments"]:
            raise NothingToDo
        payment_id = self.random.choice(bill["payments"])["payment_id"]
        return lambda store, request_id: store.reverse_bill_payment(bill["bill_id"], payment_id, "wrong", request_id=request_id)

    def edit_lot(self, store: InventoryStore) -> Send:
        lot = self.lot(store)
        change = self.random.choice([
            {"rack_location": self.random.choice("XYZ")}, {"mrp": 25},
            {"available_qty": 12, "expected_available_qty": lot["available_qty"]},
        ])
        return lambda store, request_id: store.modify_lot(lot["lot_id"], change, request_id=request_id)

    def write_off(self, store: InventoryStore) -> Send:
        lot_id, qty = self.lot(store)["lot_id"], self.random.choice([None, 1])
        return lambda store, request_id: store.write_off_lot(lot_id, qty, "DAMAGED", "broken", request_id=request_id)

    def adjust(self, store: InventoryStore) -> Send:
        lot_id, delta = self.lot(store)["lot_id"], self.random.choice([-1, 3])
        return lambda store, request_id: store.adjust_lot_stock(lot_id, delta, "count", request_id=request_id)

    def save_party(self, _store: InventoryStore) -> Send:
        name = self.random.choice([*PARTIES, "New Clinic", "Dr New"])
        return lambda store, request_id: store.save_contact("parties", name, {"phone": "9876543210"}, request_id=request_id)

    def delete_party(self, store: InventoryStore) -> Send:
        parties = store.get_meta()["parties"]
        if not parties:
            raise NothingToDo
        party_id = self.random.choice(parties)["party_id"]
        return lambda store, _request_id: store.delete_record("parties", party_id)

    def ai_call(self, _store: InventoryStore) -> Send:
        return lambda store, _request_id: store.log_ai_usage("gemini", "flash", "OK", 1, 1)

    # ---------- The world around it ----------

    def disturb(self) -> None:
        google, chance = self.google, self.random.random()
        if chance < 0.35:  # somebody else does something while the next request is being handled
            countdown = iter(range(self.random.randint(0, 6), -(10**6), -1))
            google.before(lambda call: next(countdown) == 0, self.act)
        elif chance < 0.45:
            google.fail(lambda call: call.is_upload, self.random.choice([503, requests.Timeout]), times=self.random.choice([1, 3, 5, 9]))
        elif chance < 0.55:
            google.fail(lambda call: True, self.random.choice([500, requests.ConnectionError]), times=self.random.choice([2, 6]))
        elif chance < 0.63:
            self.lose_an_answer()
        elif chance < 0.7:
            google.recover()
        elif chance < 0.78:
            google.max_lag = self.random.choice([0, 0, 3, 8, 20])
        elif chance < 0.82:
            google.advance(hours=self.random.choice([1, 30, 60]))
        else:
            name = self.random.choice(list(self.stores))
            store = self.stores[name]
            self.busy.append(store)
            try:
                if self.random.random() < 0.3:
                    self.open(name)
                else:
                    store.sync_now(compact=self.random.random() < 0.5)
            except StoreUnavailable:
                self.outcomes["sync unavailable"] += 1
            finally:
                self.busy.remove(store)

    def lose_an_answer(self) -> None:
        """The next upload is stored, but the server never hears that it worked."""
        handle = self.google._handle
        failures = iter(range(4))  # as often as the client tries before it gives up

        def lossy(call):
            answer = handle(call)
            if call.is_upload or lost:
                lost.append(call)
                if next(failures, None) is not None:
                    raise requests.ReadTimeout("answer lost")
                self.google._handle = handle
            return answer

        lost: list[Any] = []
        self.google._handle = lossy

    def run(self, steps: int) -> InventoryStore:
        for _ in range(steps):
            if self.random.random() < 0.4:
                self.disturb()
            self.act()
        self.google.__dict__.pop("_handle", None)
        self.google.recover()
        self.google.max_lag = 0
        self.google.calls += [None] * 40
        for _ in range(2):
            for store in self.stores.values():
                store.sync_now()
        self.open("fresh")
        return self.stores["fresh"]


# ---------- What must be true at the end ----------

def check_books(store: InventoryStore) -> None:
    """Recalculate stock and money from the documents, without using the app's own rules."""
    state = store._state
    expected: dict[int, float] = defaultdict(float)
    for lot in state["stock_lots"].values():
        expected[int(lot["lot_id"])] += lot["initial_qty"] + lot["free_qty"]
    for move in state["stock_movements"]:
        if move["movement_type"] in ("EDIT", "ADJUST", "WRITE_OFF"):
            expected[int(move["lot_id"])] += move["qty_delta"]
    numbers, notes = [], [doc["notes"] for doc in state["source_documents"].values()]
    for row in store.list_sale_bills()["bills"]:
        bill = store.get_sale_bill(row["bill_id"])
        numbers += [bill["bill_number"], *(note["cn_number"] for note in bill["credit_notes"])]
        notes += [bill["notes"], *(entry["note"] for entry in bill["payments"] if entry["note"].startswith("r0."))]
        assert bill["party_name"], "the party of a bill is unknown"
        returned = Counter()
        for note in bill["credit_notes"]:
            assert note["amount"] == pytest.approx(sum(item["credit_amount"] for item in note["items"]), abs=0.001)
            for item in note["items"]:
                returned[item["sale_item_id"]] += item["qty"]
        for item in bill["items"]:
            assert returned[item["sale_item_id"]] <= item["qty"] + 1e-9
            if not bill["is_void"]:  # otherwise all of it came back once: returned before, or when the bill was voided
                expected[item["lot_id"]] -= item["qty"] - returned[item["sale_item_id"]]
        assert bill["net_total"] == pytest.approx(sum(item["line_total"] for item in bill["items"]), abs=0.001)
        credit = sum(note["amount"] for note in bill["credit_notes"])
        assert credit <= bill["net_total"] + 0.001
        if bill["items"] and all(abs(returned[item["sale_item_id"]] - item["qty"]) < 1e-9 for item in bill["items"]):
            assert credit == pytest.approx(bill["net_total"], abs=0.001)
        paid = max(sum(entry["amount"] for entry in bill["payments"]), 0)
        owed = 0 if bill["is_void"] else bill["net_total"] - credit
        assert bill["amount_paid"] == pytest.approx(paid, abs=0.001)
        assert bill["balance_due"] - bill["refund_due"] == pytest.approx(owed - paid, abs=0.001)
    assert len(numbers) == len(set(numbers)), "a document number was given out twice"
    assert len(notes) == len(set(notes)), "a request was carried out twice"
    for lot_id, quantity in expected.items():
        assert store.available(lot_id) == pytest.approx(quantity, abs=0.001), f"stock of lot {lot_id}"


def simulate(google, folder, seed: int, steps: int) -> Simulation:
    simulation = Simulation(google, folder, seed)
    fresh = simulation.run(steps)
    for name, store in simulation.stores.items():
        assert without_volatile(store) == without_volatile(fresh), f"{name} has different data"
        assert not store.get_sync_status()["unusable_events"]
        assert not store.disk.journal()
    for bill_id in simulation.confirmed["sale_bills"]:  # raises NotFound if it is gone
        bill = fresh.get_sale_bill(bill_id)
        if not bill["is_void"] and not bill["credit_notes"]:  # it can still be worked with under the number the user knows
            with pytest.raises(Conflict):
                fresh.record_bill_payment(bill_id, 10**6)
    for doc_id in simulation.confirmed["source_documents"]:
        assert fresh.get_source_document(doc_id)["items"]
    check_books(fresh)
    fresh.get_analytics()
    simulation.outcomes["ids followed"] = sum(map(len, fresh._state["aliases"].values()))
    simulation.outcomes.update(f"left out: {event['type']}" for event in fresh._state["dropped_events"])
    return simulation


@pytest.mark.parametrize("seed", range(24))
def test_random_work_on_several_servers(google, tmp_path, seed):
    simulate(google, tmp_path, seed, steps=70)
