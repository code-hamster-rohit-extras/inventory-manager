"""Reading bills with AI, uploads, and what happens when something goes wrong. The AI service is simulated."""
from __future__ import annotations

import io
import json
import time

import pytest
from google.genai import _api_client as genai_client
from PIL import Image

from app import config, extraction
from app.extraction import _Answer

from .helpers import AI_ANSWER, INTAKE, photo, take_in


def send(client, *files, **data):
    return client.post("/api/intake/extract", files=[("files", file) for file in files] or None, data=data)


def test_from_photo_to_stock(client, ai):
    result = send(client, ("bill.jpg", photo()), text="also 5 free strips").json()
    bill = result["extracted"]
    assert (bill["company_name"], bill["bill_date"], bill["grand_total"], bill["ai_model"]) == ("Cipla Ltd", "2026-12-05", 1120.0, "gemini-a")
    line = bill["items"][0]
    assert (line["qty"], line["purchase_rate"], line["gst_pct"], line["confidence"], line["warnings"]) == (10, 100.0, 12.0, "high", [])
    assert bill["extra_fields"] == {"GSTIN": "27AAAAA0000A1Z5"} and line["extra_fields"] == {"Mfg": "05/25"} and bill["review_flags"] == []
    assert [file["original_filename"] for file in result["staged_images"]] == ["bill.jpg", "pasted_note.txt"]
    assert client.get(result["staged_images"][0]["preview_url"]).headers["content-type"] == "image/jpeg"
    saved = client.post("/api/intake/commit", json={**INTAKE, **bill, "entry_mode": "AI", "staging_tokens": [file["token"] for file in result["staged_images"]]})
    document = client.get(f"/api/intake/documents/{saved.json()['doc_id']}").json()
    assert [image["content_type"] for image in document["images"]] == ["image/jpeg", "text/plain; charset=utf-8"]
    shown = client.get(f"/api/uploads/{document['images'][0]['stored_rel_path']}")
    assert shown.status_code == 200 and shown.headers["content-type"] == "image/jpeg" and "private" in shown.headers["cache-control"]
    assert send(client, ("again.jpg", photo())).json()["duplicates"][0]["doc_id"] == document["doc_id"]


def test_next_model_is_asked_when_one_fails(client, ai):
    ai.answers = [RuntimeError("503 overloaded"), {"items": "nonsense"}, AI_ANSWER]
    assert send(client, text="x").status_code == 503, "only two models are configured"
    ai.answers, ai.asked = [ValueError("no JSON"), AI_ANSWER], []
    assert send(client, text="x").json()["extracted"]["ai_model"] == "gemini-b"
    usage = client.get("/api/status").json()["ai"]["usage_by_provider"]["gemini"]
    assert usage["calls"] == 4 and usage["ok_calls"] == 1 and usage["error_calls"] == 3


@pytest.mark.parametrize(("problem", "advice"), [
    ("429 RESOURCE_EXHAUSTED quota", "quota"), ("400 API key not valid AIza-secret-key", "GEMINI_API_KEY"), ("The read operation timed out", "too long"),
    ("[Errno 11001] getaddrinfo failed: could not resolve", "internet connection"), ("something else", "sharper photo"),
])
def test_understandable_problems_and_photos_are_kept(client, ai, problem, advice, caplog):
    ai.answers = [RuntimeError(problem)]
    response = send(client, ("bill.jpg", photo()))
    body = response.json()
    assert response.status_code == 503 and body["code"] == "ai_failed" and advice in body["detail"] and "Add Manually" in body["detail"]
    assert "AIza" not in response.text and "AIza" not in caplog.text and "AIza" not in json.dumps(client.get("/api/backup/export").json())
    saved = client.post("/api/intake/commit", json={**INTAKE, "staging_tokens": [body["staged_images"][0]["token"]]}).json()
    assert len(client.get(f"/api/intake/documents/{saved['doc_id']}").json()["images"]) == 1


def test_time_is_limited(client, ai, monkeypatch):
    monkeypatch.setattr(config, "AI_TIME_BUDGET_SEC", 10)
    now = [time.monotonic()]
    monkeypatch.setattr("app.extraction.time.monotonic", lambda: now[0])

    def slow(_material, model, timeout):
        ai.asked.append(model)
        now[0] += timeout
        raise TimeoutError("timed out")

    monkeypatch.setattr(extraction, "_ask_gemini", slow)
    assert send(client, text="x").status_code == 503 and ai.asked == ["gemini-a"], "there is no time left for the second one"


def test_without_a_key(client):
    response = send(client, text="x")
    assert response.status_code == 503 and response.json()["code"] == "ai_not_configured"


def test_too_many_requests(client, ai, monkeypatch):
    monkeypatch.setattr(config, "AI_REQUESTS_PER_MINUTE", 2)
    assert [send(client, text="x").status_code for _ in range(3)] == [200, 200, 429]


def test_openai_only_within_its_budget(client, ai, monkeypatch):
    asked = []
    monkeypatch.setattr(extraction, "_ask_openai", lambda *_: asked.append(1) or _Answer(AI_ANSWER, 1, 1, 0.76))
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    monkeypatch.setattr(config, "ENABLE_OPENAI_FALLBACK", True)
    monkeypatch.setattr(config, "OPENAI_API_KEY", "sk")
    assert send(client, text="x").json()["extracted"]["ai_provider"] == "openai"
    assert send(client, text="x").json()["code"] == "ai_not_configured" and len(asked) == 1, "0.76 + 0.05 is above the limit of 0.80"


def test_usage_that_cannot_be_recorded_does_not_matter(cloud, google, ai):
    browser = cloud("asha@example.com")
    browser.get("/api/meta")
    google.fail(lambda call: call.is_upload, 503)
    response = send(browser, ("bill.jpg", photo()))
    assert response.status_code == 200 and response.json()["extracted"]["items"]
    assert response.json()["staged_images"] == [] and "could not be stored" in response.json()["warnings"][0]


# ---------- Uploads ----------

@pytest.mark.parametrize(("name", "content", "message"), [
    ("bill.jpg", b"\xff\xd8\xff broken", "'bill.jpg' is damaged"),
    ("bill.png", photo(kind="PNG")[:60], "'bill.png' is damaged"),
    ("page.html", b"<script>alert(1)</script>", "cannot be read"),
    ("run.exe", b"MZ\x00\x00", "cannot be read"),
    ("empty.jpg", b"", "Add at least one"),
])
def test_unusable_files(client, ai, name, content, message):
    response = send(client, (name, content))
    assert response.status_code == 400 and message in response.json()["detail"] and ai.asked == []


def test_nothing_sent(client, ai):
    assert "Add at least one" in send(client, text="  ").json()["detail"]


def test_enormous_picture(client, ai, monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    assert "damaged" in send(client, ("huge.png", photo((200, 200), "PNG"))).json()["detail"]


def test_too_much_at_once(client, ai, monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_BYTES", 5000)
    assert "too large" in send(client, ("a.txt", b"x" * 3000), ("b.txt", b"x" * 3000)).json()["detail"]
    monkeypatch.setattr(config, "MAX_UPLOAD_FILES", 1)
    assert "At most 1" in send(client, ("a.txt", b"x"), ("b.txt", b"x")).json()["detail"]


def test_photos_are_turned_and_shrunk(client, ai):
    exif = Image.Exif()
    exif[0x0112] = 6  # taken with the phone held upright
    send(client, ("phone.jpg", photo((4000, 3000), exif=exif)), ("clear.png", photo((50, 50), "PNG", "RGBA", color=(0, 0, 0, 0))), ("scan.pdf", b"%PDF-1.4"))
    files = ai.asked[0][1].files
    first, second = (Image.open(io.BytesIO(content)) for content, _ in files[:2])
    assert first.size == (1200, 1600) and second.convert("RGB").getpixel((25, 25)) == (255, 255, 255)
    assert files[2] == (b"%PDF-1.4", "application/pdf")


def test_script_disguised_as_text_stays_text(client, ai):
    token = send(client, ("notes.txt", b"<script>alert(1)</script>")).json()["staged_images"][0]["token"]
    response = client.get(f"/api/staging/{token}")
    assert response.headers["content-type"].startswith("text/plain") and response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("address", ["/api/staging/..", "/api/staging/%2e%2e%2fsession_secret", "/api/uploads/../../secret/x", "/api/uploads/x/y.jpg", "/api/uploads/"])
def test_no_way_out_of_the_folder(client, address):
    assert client.get(address).status_code in (400, 404)


# ---------- Checking what the model says ----------

@pytest.mark.parametrize("data", [
    {}, {"items": None}, {"items": [None, 5, "x", {}]}, {"items": [{"product_name": None, "qty": None, "warnings": "x", "extra_fields": 5 * [None]}]},
    {"items": [{"qty": 1e400, "mrp": float("nan"), "gst_pct": 1800, "discount_pct": -5, "purchase_rate": "ten"}]},
    {"company_name": {"a": 1}, "bill_date": ["x"], "extra_fields": {"a": {"b": 1}}, "notes": 5, "items": []},
])
def test_strange_answers_become_a_usable_form(data):
    bill = extraction.check(data)
    json.dumps(bill, allow_nan=False)
    for item in bill["items"]:
        assert 0 <= item["gst_pct"] <= 100 and item["qty"] >= 0 and item["confidence"] in ("high", "medium", "low") and item["warnings"]
    assert bill["bill_date"] == ""


def test_things_that_do_not_add_up_are_pointed_out():
    line = {"product_name": "A", "qty": 10, "purchase_rate": 10, "gst_pct": 12, "line_total": 500, "expiry_date": "soon", "confidence": "high"}
    bill = extraction.check({"bill_date": "yesterday", "grand_total": 900, "items": [line]})
    warnings = " ".join(bill["items"][0]["warnings"])
    assert "but the bill says 500.00" in warnings and "'soon' could not be read" in warnings and bill["items"][0]["confidence"] == "medium"
    assert "'yesterday' could not be read" in bill["review_flags"][0] and "add up to 500.00" in bill["review_flags"][1]


# ---------- The real client library, with a simulated connection ----------

def test_request_to_gemini(monkeypatch):
    seen = {}
    answer = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(AI_ANSWER)}]}}], "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 7},
    }
    for library in filter(None, (getattr(genai_client, name, None) for name in ("httpx", "httpx2"))):  # which one depends on its version
        def send_request(_client, request, _library=library, **_options):
            seen.update(url=str(request.url), body=json.loads(request.read()), key=request.headers.get("x-goog-api-key"), timeout=request.extensions["timeout"])
            return _library.Response(200, json=answer, request=request)

        monkeypatch.setattr(library.Client, "send", send_request)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "secret-key")
    result = extraction._ask_gemini(extraction.Material([(b"%PDF-", "application/pdf")], ["note"]), "gemini-a", 25)
    assert result.data == AI_ANSWER and (result.input_tokens, result.output_tokens) == (11, 7)
    assert "gemini-a:generateContent" in seen["url"] and seen["key"] == "secret-key" and "secret-key" not in seen["url"]
    assert max(value for value in seen["timeout"].values() if value) <= 25
    assert "responseSchema" in seen["body"]["generationConfig"] or "responseJsonSchema" in seen["body"]["generationConfig"]


def test_example_intake_can_be_saved(client):
    assert take_in(client)["lots_created"] == 1
