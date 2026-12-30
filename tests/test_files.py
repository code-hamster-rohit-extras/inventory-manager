"""Photos and PDFs: recognised by content, staged, filed with the intake, and found again."""
from __future__ import annotations

import pytest

from app.errors import InvalidInput, NotFound
from app.store.engine import FileCopy
from app.uploads import identify

JPEG = b"\xff\xd8\xff\xe0" + b"j" * 50
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 50
PDF = b"%PDF-1.7\n" + b"d" * 50
BILL = {
    "stockist_name": "Raj Medical", "company_name": "Cipla", "bill_no": "C-1", "bill_date": "2026-12-01",
    "items": [{"product_name": "Dolo", "qty": 5, "purchase_rate": 1, "mrp": 2}],
}


# ---------- What a file is ----------

@pytest.mark.parametrize(("content", "name", "kind", "mime"), [
    (JPEG, "bill.jpg", "image", "image/jpeg"), (JPEG, "scan.png", "image", "image/jpeg"), (PNG, "x", "image", "image/png"),
    (b"GIF89a...", "a.gif", "image", "image/gif"), (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "a.webp", "image", "image/webp"),
    (b"\x00\x00\x00\x18ftypheic\x00\x00", "IMG_1.HEIC", "image", "image/heic"), (PDF, "bill", "pdf", "application/pdf"),
    (b"Dolo, 10", "list.csv", "text", "text/plain; charset=utf-8"), ("दवा 10".encode(), "note.txt", "text", "text/plain; charset=utf-8"),
])
def test_file_types_are_recognised_by_content(content, name, kind, mime):
    upload = identify(content, name)
    assert (upload.kind, upload.mime) == (kind, mime)


@pytest.mark.parametrize(("content", "name"), [
    (b"<html><script>alert(1)</script>", "page.html"), (b"<svg onload=alert(1)>", "logo.svg"), (b"MZ\x90\x00", "setup.exe"), (b"PK\x03\x04", "sheet.xlsx"),
    (b"\x00\x01\x02" * 50, "data.txt"), (b"<html>", "bill.jpg"),
])
def test_other_files_are_refused(content, name):
    with pytest.raises(InvalidInput, match="cannot be read"):
        identify(content, name)


def test_text_in_any_encoding():
    assert identify("Dolo ₹10".encode("utf-16"), "a.txt").text() == "Dolo ₹10"
    assert identify("\ufeffDolo ₹10".encode(), "a.csv").text() == "Dolo ₹10"
    assert identify("Café".encode("cp1252"), "a.txt").text() == "Café"


@pytest.mark.parametrize("name", ["../../etc/passwd", "C:\\temp\\bill.jpg", "a" * 300 + ".jpg", "बिल.jpg", "", ".jpg", "x\r\nSet-Cookie: a.jpg", "a/b.jpg"])
def test_stored_names_are_harmless(name):
    safe = identify(JPEG, name).safe_name()
    assert safe.endswith(".jpg") and "/" not in safe and "\\" not in safe and ".." not in safe and len(safe) < 80 and safe.isascii()


# ---------- From the form to the folder ----------

@pytest.mark.parametrize("place", ["local", "vercel", "own computer"])
def test_photo_follows_its_bill(place, store, server, google):
    if place == "local":
        saving = opening = store
    elif place == "vercel":
        saving, opening = server("A"), server("B")
    else:
        saving = opening = server("PC", write_through=False)
    staging = server("C") if place == "vercel" else saving  # uploaded to one server, saved by another
    tokens = [staging.stage_file(identify(JPEG, "bill.jpg"))["token"], staging.stage_file(identify(PDF, "a" * 200 + ".pdf"))["token"]]
    assert saving.open_staged(tokens[0]).read_bytes() == JPEG
    result = saving.commit_intake(BILL, tokens)
    assert result["warnings"] == []
    if place == "own computer":
        saving.sync_now()
    opening.sync_now()
    images = opening.get_source_document(result["doc_id"])["images"]
    assert [image["stored_rel_path"].rsplit("/", 1)[1] for image in images] == ["photo_1.jpg", "doc_2.pdf"]
    assert [opening.open_photo(image["stored_rel_path"]).read_bytes() for image in images] == [JPEG, PDF]
    if place != "local":
        folder = images[0]["stored_rel_path"].rsplit("/", 1)[0]
        assert [file["name"] for file in google.in_folder(f"intake_photos/{folder}")] == ["doc_2.pdf", "photo_1.jpg"]
        assert not [file for file in google.files.values() if file["name"] in tokens], "staged copy was left behind"


def test_photos_survive_a_refused_save(server):
    store = server("A")
    token = store.stage_file(identify(JPEG, "bill.jpg"))["token"]
    with pytest.raises(InvalidInput):
        store.commit_intake({**BILL, "items": [{"product_name": "Dolo", "qty": 0}]}, [token])
    result = server("B").commit_intake(BILL, [token])
    assert result["warnings"] == []


def test_photo_that_cannot_be_filed_yet_is_filed_when_opened(server, google):
    store = server("A")
    token = store.stage_file(identify(JPEG, "bill.jpg"))["token"]
    google.fail(lambda call: call.method == "PATCH", 500)
    result = store.commit_intake(BILL, [token])
    assert "still has to be moved" in result["warnings"][0]
    google.recover()
    other = server("B")
    image = other.get_source_document(result["doc_id"])["images"][0]
    assert other.open_photo(image["stored_rel_path"]).read_bytes() == JPEG


def test_staging_is_cleaned_up_but_never_a_photo_that_is_still_needed(server, google):
    store = server("A")
    forgotten = store.stage_file(identify(PNG, "forgotten.png"))["token"]
    needed = store.stage_file(identify(JPEG, "bill.jpg"))["token"]
    google.fail(lambda call: call.method == "PATCH", 500)
    store.commit_intake(BILL, [needed])
    google.recover()
    google.advance(days=5)
    store._snapshot = store._snapshot.__class__()
    store.sync_now(compact=True)
    staged = [file["name"] for file in google.in_folder("_system/staging")]
    assert forgotten not in staged and needed in staged


def test_repeated_save_after_a_lost_answer_reports_no_missing_photo(server):
    a, b = server("A"), server("B")
    token = a.stage_file(identify(JPEG, "bill.jpg"))["token"]
    first = a.commit_intake(BILL, [token], request_id="r1")
    again = b.commit_intake(BILL, [token], request_id="r1")  # the browser never got the first answer
    assert again["doc_id"] == first["doc_id"] and again["warnings"] == []
    assert len(b.list_source_documents()) == 1


def test_missing_photo_is_reported_but_does_not_block_the_save(server):
    result = server("A").commit_intake(BILL, ["0" * 32 + "_bill.jpg"])
    assert result["warnings"] == ["bill.jpg is no longer available and was not attached."]


@pytest.mark.parametrize("token", ["..", "../../state_cache.json", "0" * 32 + "_../x", "0" * 32 + "_a/b.jpg", "", "x" * 500, "0" * 32 + "_..jpg.."])
def test_file_references_cannot_leave_the_folder(store, token):
    with pytest.raises(InvalidInput):
        store.open_staged(token)
    with pytest.raises(InvalidInput):
        store.commit_intake(BILL, [token])


@pytest.mark.parametrize("path", ["../state_cache.json", "2026-12/../../state_cache.json", "/etc/passwd", "state_cache.json", "a/b.jpg", "C:/Windows/win.ini"])
def test_only_known_photos_are_served(store, path):
    with pytest.raises(InvalidInput):  # NotFound is one, too
        store.open_photo(path)


def test_photo_deleted_in_drive(server, google):
    store = server("A")
    result = store.commit_intake(BILL, [store.stage_file(identify(JPEG, "bill.jpg"))["token"]])
    image = store.get_source_document(result["doc_id"])["images"][0]
    del google.files[google.named("photo_1.jpg")[0]["id"]]
    with pytest.raises(NotFound, match="no longer in Google Drive"):
        server("B").open_photo(image["stored_rel_path"])


# ---------- Bill PDFs ----------

def test_pdf_copy_is_replaced_not_duplicated(server, google):
    store = server("A")
    for content in (b"first", b"second"):
        assert store.store_files([FileCopy("bills/2026-12/EB-1.pdf", "estimated_bills/2026-12", "EB-1.pdf", content, overwrite=True)]) == []
    assert [file["content"] for file in google.in_folder("estimated_bills/2026-12")] == [b"second"]


def test_pdf_that_cannot_be_stored_is_reported(server, google):
    store = server("A")
    google.fail(lambda call: call.name == "EB-1.pdf", 500)
    assert store.store_files([FileCopy("bills/EB-1.pdf", "estimated_bills", "EB-1.pdf", b"x")]) == ["EB-1.pdf"]


def test_upload_queue_survives_a_restart(server, google):
    google_down = server("PC", write_through=False)
    google_down.store_files([FileCopy("bills/EB-1.pdf", "estimated_bills", "EB-1.pdf", b"x")])
    restarted = server("PC", write_through=False)
    assert restarted.get_sync_status()["pending_files"] == 1
    restarted.sync_now()
    assert google.named("EB-1.pdf") and restarted.get_sync_status()["pending_files"] == 0
