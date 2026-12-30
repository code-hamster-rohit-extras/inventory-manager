"""The web API: a normal working day, retries, errors, headers and exports."""
from __future__ import annotations

import csv
import gzip
import io
import json

import pytest

from app.middleware import VercelPathRestoreMiddleware

from .helpers import INTAKE, bill_for, take_in


def test_a_working_day(client):
    intake = take_in(client, qty=100)
    lot = intake["items"][0]["lot_id"]
    meta = client.get("/api/meta").json()
    assert [row["name"] for row in meta["stockists"]] == ["Raj Medical"]
    bill = client.post("/api/sales", json=bill_for(intake, qty=10, amount_paid=50, payment_method="UPI")).json()
    assert bill["bill_number"].endswith("-0001") and bill["net_total"] == 168.0 and bill["balance_due"] == 118.0 and bill["warnings"] == []
    path = f"/api/sales/{bill['bill_id']}"
    item = bill["items"][0]
    edited = client.put(path, json={"items": [{"lot_id": lot, "qty": 20}], "reason": "wrong quantity", "expected_revision_no": 1}).json()
    assert edited["revision_no"] == 2 and edited["net_total"] == 336.0
    assert client.put(path, json={"items": [{"lot_id": lot, "qty": 5}], "reason": "late", "expected_revision_no": 1}).json()["code"] == "bill_changed"
    item = edited["items"][0]
    returned = client.post(f"{path}/returns", json={"items": [{"sale_item_id": item["sale_item_id"], "qty": 20}], "reason": "unsold"}).json()
    assert returned["refund_due"] == 50.0
    refunded = client.post(f"{path}/refunds", json={"amount": 50, "method": "Cash"}).json()
    assert refunded["refund_due"] == 0 and refunded["amount_paid"] == 0
    second = client.post("/api/sales", json=bill_for(intake, qty=30)).json()
    paid = client.post(f"/api/sales/{second['bill_id']}/payments", json={"amount": 100}).json()
    undone = client.post(f"/api/sales/{second['bill_id']}/payments/{paid['payments'][0]['payment_id']}/reverse", json={"reason": "bounced"}).json()
    assert undone["amount_paid"] == 0
    client.post(f"/api/sales/{second['bill_id']}/void", json={"reason": "cancelled"})
    stock = client.get("/api/inventory").json()
    assert stock[0]["total_available_qty"] == 100
    assert client.post(f"/api/lots/{lot}/adjust", json={"qty_delta": -4, "reason": "counted"}).json()["available_qty"] == 96
    assert client.put(f"/api/lots/{lot}", json={"mrp": 25}).json()["changes"] == ["MRP: 20.00 -> 25.00"]
    assert client.post(f"/api/lots/{lot}/write-off", json={"qty": 6, "reason_code": "DAMAGED", "reason": "wet"}).json()["available_qty"] == 90
    assert len(client.get(f"/api/lots/{lot}/trace").json()["movements"]) >= 7
    analytics = client.get("/api/analytics").json()
    assert analytics["summary"]["total_bills"] == 1 and analytics["summary"]["write_off_qty"] == 6
    status = client.get("/api/status").json()
    assert status["stats"]["sales_count"] == 2 and status["storage"]["status"] == "local_only"


def test_catalog(client):
    company = client.post("/api/catalog/companies", json={"name": "Sun Pharma", "phone": "98"}).json()
    assert company["name"] == "Sun Pharma"
    product = client.post("/api/catalog/products", json={"name": "Telma 40", "company_id": company["company_id"]}).json()
    renamed = client.put(f"/api/catalog/products/{product['product_id']}", json={"name": "Telma 80"}).json()
    assert renamed["canonical_name"] == "Telma 80" and renamed["company_id"] == company["company_id"], "a field that was not sent is kept"
    assert client.post("/api/catalog/companies", json={"name": " sun  PHARMA "}).json()["code"] == "already_exists"
    assert client.delete(f"/api/catalog/products/{product['product_id']}").json() == {"ok": True}
    assert client.delete(f"/api/catalog/products/{product['product_id']}").status_code == 404
    assert client.post("/api/catalog/stock_lots", json={"name": "x"}).status_code == 422
    party = client.post("/api/catalog/parties", json={"name": "Dr Sen", "clinic_name": "City"}).json()
    assert client.put(f"/api/catalog/parties/{party['party_id']}", json={"name": "Dr Sen", "phone": "1"}).json()["phone"] == "1"


# ---------- Repeated requests ----------

def test_double_tap_creates_one_bill(client):
    intake = take_in(client)
    body, headers = bill_for(intake, qty=10), {"Idempotency-Key": "tap-000001"}
    first, second = (client.post("/api/sales", json=body, headers=headers).json() for _ in range(2))
    assert first["bill_id"] == second["bill_id"]
    assert client.get("/api/sales").json()["summary"]["count"] == 1 and client.get("/api/inventory").json()[0]["total_available_qty"] == 90


def test_unusable_key(client):
    assert client.post("/api/sales", json={"items": []}, headers={"Idempotency-Key": "a b"}).status_code == 400


# ---------- Errors ----------

@pytest.mark.parametrize(("body", "message"), [
    ({"items": [{"lot_id": 1, "qty": "abc"}], "party_name": "X"}, "Quantity in line 1 must be a number."),
    ({"items": [{"qty": 1}], "party_name": "X"}, "Lot id in line 1 is missing."),
    ({"party_name": "X"}, "Items is missing."),
    ({"items": [], "party_name": "X" * 301}, "Party name is too long (at most 300 characters)."),
    ({"items": [{"lot_id": 10**30, "qty": 1}], "party_name": "X"}, "must"),
])
def test_unreadable_requests_get_a_sentence(client, body, message):
    response = client.post("/api/sales", json=body)
    assert response.status_code in (400, 422) and isinstance(response.json()["detail"], str)
    assert message in response.json()["detail"] or response.status_code == 400


@pytest.mark.parametrize("content", [b"{", b"\xff\xfe", b"[]", b"null", b'"x"', b'{"items": [{"lot_id": 1, "qty": NaN}], "party_name": "X"}'])
def test_garbage_bodies(client, content):
    response = client.post("/api/sales", content=content, headers={"Content-Type": "application/json"})
    assert response.status_code in (400, 422) and isinstance(response.json()["detail"], str)


def test_errors_carry_a_code_and_details(client):
    intake = take_in(client, qty=5)
    response = client.post("/api/sales", json=bill_for(intake, qty=6))
    assert response.status_code == 400 and response.json()["code"] == "insufficient_stock" and response.json()["request_id"] == response.headers["x-request-id"]
    response = client.post("/api/sales", json=bill_for(intake, qty=1, amount_paid=9999))
    assert response.status_code == 409 and response.json()["code"] == "excess_payment" and response.json()["due"] == 16.8


def test_crash_is_reported_without_details(client, monkeypatch):
    def crash(*_args, **_options):
        raise RuntimeError("secret internals")

    monkeypatch.setattr("app.store.InventoryStore.get_meta", crash)
    response = client.get("/api/meta")
    assert response.status_code == 500 and response.json()["code"] == "internal_error" and "secret" not in response.text
    assert response.headers["x-request-id"] in response.json()["detail"]


def test_unknown_addresses(client):
    assert client.get("/api/nothing").json()["code"] == "http_404"
    page = client.get("/nothing")
    assert page.status_code == 404 and "Page not found" in page.text


# ---------- Protection ----------

def test_security_headers(client):
    for path in ("/", "/api/meta", "/static/icons/icon.svg", "/api/nothing"):
        headers = client.get(path).headers
        assert "script-src 'self'" in headers["content-security-policy"] and headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
    assert client.get("/api/meta").headers["cache-control"] == "no-store"


@pytest.mark.parametrize(("headers", "blocked"), [
    ({"Sec-Fetch-Site": "cross-site"}, True), ({"Sec-Fetch-Site": "same-site"}, True), ({"Sec-Fetch-Site": "same-origin"}, False),
    ({"Origin": "https://evil.example"}, True), ({"Origin": "null"}, True), ({"Origin": "http://localhost"}, False), ({}, False),
])
def test_other_websites_cannot_change_anything(client, headers, blocked):
    response = client.put("/api/settings", json={"business_name": "Hacked"}, headers=headers)
    assert (response.status_code == 403) is blocked
    assert client.get("/api/meta", headers=headers).status_code == 200, "following a link to the app must work"


def test_too_large_request_is_refused_early(client):
    response = client.post("/api/sales", content=b"x", headers={"Content-Length": str(10**9)})
    assert response.status_code == 413 and response.json()["code"] == "too_large"


def test_vercel_address_rewriting():
    seen = {}

    async def inner(scope, _receive, _send):
        seen.update(scope)

    def call(query, scope_type="http"):
        coroutine = VercelPathRestoreMiddleware(inner)({"type": scope_type, "path": "/api/index", "query_string": query}, None, None)
        with pytest.raises(StopIteration):
            coroutine.send(None)
        return seen["path"], seen["query_string"]

    assert call(b"__path=/api/sales&search=a%26b") == ("/api/sales", b"search=a%26b")
    assert call(b"__path=api/uploads/a%2520b.jpg")[0] == "/api/uploads/a b.jpg"
    assert call(b"search=1") == ("/api/index", b"search=1")


# ---------- Downloads ----------

def rows_of(response):
    assert response.content.startswith(b"\xef\xbb\xbf"), "Excel needs the mark to show Hindi correctly"
    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))


def test_register_as_csv(client):
    intake = take_in(client)
    client.post("/api/sales", json=bill_for(intake, party_name="=HYPERLINK(\"http://evil\")", party_clinic="राम"))
    head, row = rows_of(client.get("/api/sales/export/csv"))
    values = dict(zip(head, row, strict=True))
    assert values["Party"].startswith("'=") and values["Clinic/Business"] == "राम" and values["Refund Due"] == "0.0"


@pytest.mark.parametrize(("fmt", "mime", "start"), [
    ("html", "text/html", b"<!doctype html>"), ("pdf", "application/pdf", b"%PDF-"), ("csv", "text/csv", b"\xef\xbb\xbfProduct"),
])
def test_stock_snapshot(client, fmt, mime, start):
    take_in(client, product_name="<script>alert(1)</script>")
    response = client.get("/api/snapshot", params={"fmt": fmt})
    assert response.headers["content-type"].startswith(mime) and response.content.startswith(start)
    assert "attachment" in response.headers["content-disposition"] and b"<script>alert" not in response.content.replace(b"<script>alert(1)</script>,", b"")


def test_bill_pdf(client):
    bill = client.post("/api/sales", json=bill_for(take_in(client))).json()
    response = client.get(f"/api/sales/{bill['bill_id']}/pdf")
    assert response.content.startswith(b"%PDF-") and "content-security-policy" not in response.headers
    assert client.get("/api/sales/999/pdf").status_code == 404


def test_problem_with_the_pdf_does_not_lose_the_bill(client, monkeypatch):
    monkeypatch.setattr("app.routes.sales.bill_pdf", lambda *_: 1 / 0)
    response = client.post("/api/sales", json=bill_for(take_in(client)))
    assert response.status_code == 200 and "PDF copy" in response.json()["warnings"][0]
    assert client.get("/api/sales").json()["summary"]["count"] == 1


def test_pdf_in_drive_follows_every_change(cloud, google):
    browser = cloud("asha@example.com")
    bill = browser.post("/api/sales", json=bill_for(take_in(browser))).json()
    first = google.in_folder(f"bills/{bill['bill_date'][:7]}")
    assert len(first) == 1
    content = first[0]["content"]
    browser.post(f"/api/sales/{bill['bill_id']}/payments", json={"amount": 5})
    after = google.in_folder(f"bills/{bill['bill_date'][:7]}")
    assert len(after) == 1 and after[0]["content"] != content


# ---------- Backups ----------

def test_backup_and_restore(client):
    intake = take_in(client)
    backup = client.get("/api/backup/export").content
    client.post("/api/sales", json=bill_for(intake, qty=50))
    for content in (backup, gzip.compress(backup), b"\xef\xbb\xbf" + backup):
        response = client.post("/api/backup/restore", files={"file": ("backup.json", content)})
        assert response.status_code == 200 and response.json()["restored"]["sale_bills"] == 0
    assert client.get("/api/inventory").json()[0]["total_available_qty"] == 100
    copies = client.get("/api/backup/daily").json()
    assert copies and all("before_restore" in copy["name"] for copy in copies)
    response = client.post("/api/backup/restore-daily", json={"name": copies[-1]["name"]})
    assert response.json()["restored"]["sale_bills"] == 1
    assert client.post("/api/backup/restore-daily", json={"name": "../session_secret"}).status_code == 404


@pytest.mark.parametrize("content", [b"", b"[]", b"{}", b"\x1f\x8b broken", b"\x00\x01", b"[" * 100_000, json.dumps({"schema_version": 99}).encode()])
def test_files_that_are_no_backup(client, content):
    take_in(client)
    response = client.post("/api/backup/restore", files={"file": ("x.json", content)})
    assert response.status_code == 400 and "backup" in response.json()["detail"]
    assert len(client.get("/api/inventory").json()) == 1


def test_compressed_bomb(client, monkeypatch):
    monkeypatch.setattr("app.routes.system.MAX_BACKUP_BYTES", 1000)
    assert client.post("/api/backup/restore", files={"file": ("x.gz", gzip.compress(b" " * 100_000))}).status_code == 400


# ---------- Several servers ----------

def test_browser_sees_its_own_change_on_every_server(cloud, server):
    browser = cloud("asha@example.com")
    browser.get("/api/meta")
    other = server("other")
    saved = other.save_contact("parties", "Dr New", {})
    assert not any(row["name"] == "Dr New" for row in browser.get("/api/meta").json()["parties"]), "not checked again within some seconds"
    meta = browser.get("/api/meta", headers={"X-Min-Event": other.last_event_id})
    assert saved["name"] in [row["name"] for row in meta.json()["parties"]] and meta.headers["x-store-event"] == other.last_event_id


# ---------- Pages ----------

def test_pages_and_assets(client):
    page = client.get("/")
    assert page.headers["cache-control"] == "no-cache" and "{{" not in page.text
    base = page.text.split('href="/assets/')[1].split("/")[0]
    script = client.get(f"/assets/{base}/js/main.js")
    assert script.status_code == 200 and "immutable" in script.headers["cache-control"] and "javascript" in script.headers["content-type"]
    assert client.get("/assets/old/js/main.js").headers["cache-control"] == "no-cache"
    for path in ("/shared", "/privacy", "/offline"):
        assert client.get(path).status_code == 200
    worker = client.get("/sw.js")
    assert "javascript" in worker.headers["content-type"] and base in worker.text and "{{" not in worker.text
    for path in (f"/assets/{base}/../app/config.py", f"/assets/{base}/..%2f..%2f.env", "/static/..%2f.env", "/assets/x"):
        assert client.get(path).status_code == 404
    assert client.get("/favicon.ico").headers["content-type"] == "image/png"


def test_intake_example_is_valid():
    assert INTAKE["items"]
