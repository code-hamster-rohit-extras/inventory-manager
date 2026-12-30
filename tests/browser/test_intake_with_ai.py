"""From a photo of a supplier's bill to stock. The AI service is simulated."""
from __future__ import annotations

from playwright.sync_api import expect

from tests.helpers import AI_ANSWER, photo


def _choose(page, *files) -> None:
    if page.locator("#uploadZone").is_hidden():
        page.click("#btnUploadToggle")
    page.set_input_files("#uploadGallery", [{"name": name, "mimeType": kind, "buffer": content} for name, kind, content in files])


def test_photo_is_read_checked_and_saved(visit, ai):
    shop = visit()
    page = shop.page
    _choose(page, ("bill.jpg", "image/jpeg", photo((3000, 2000))), ("list.pdf", "application/pdf", b"%PDF-1.4 tiny"), ("song.mp3", "audio/mpeg", b"x"))
    shop.says("“song.mp3” cannot be read")
    expect(page.locator("#uploadFiles .photo")).to_have_count(1)
    expect(page.locator("#uploadFiles .file-chip")).to_contain_text("list.pdf")
    page.fill("#uploadText", "and 5 strips free")
    page.click("#btnExtract")
    expect(page.locator("#intakeTitle")).to_have_text("Check and Save")
    expect(page.locator("#intakeCompany input")).to_have_value("Cipla Ltd")
    expect(page.locator("#intakeDate")).to_have_value("2026-12-05")
    expect(page.locator("#intakeLines [name=purchase_rate]")).to_have_value("100")
    expect(page.locator("#intakeLines")).to_contain_text("high confidence")
    expect(page.locator("#intakePhotos img")).to_have_js_property("complete", True)
    assert page.evaluate("document.querySelector('#intakePhotos img').naturalWidth") == 1600  # made smaller before sending
    page.locator("#intakePhotos [data-zoom]").click()
    expect(shop.dialog("Photo").locator("img")).to_be_visible()
    page.keyboard.press("Escape")

    page.wait_for_timeout(600)
    shop.open()  # the phone has closed the app: photos and lines are still there
    expect(page.locator("#intakePhotos img")).to_be_visible()
    page.click("#btnIntakeSave")
    shop.says("Saved.")
    page.locator("#documentList").get_by_role("button", name="View").click()
    document = shop.dialog("Bill INV/7")
    expect(document.locator(".photo img")).to_be_visible()
    expect(document.locator(".file-chip")).to_have_count(2)
    expect(document).to_contain_text("27AAAAA0000A1Z5")
    assert shop.in_stock() == [10]


def test_bill_is_typed_by_hand_when_the_ai_is_down(visit, ai):
    ai.answers = [RuntimeError("503 overloaded")]
    shop = visit()
    page = shop.page
    _choose(page, ("bill.jpg", "image/jpeg", photo()))
    page.click("#btnExtract")
    expect(page.locator("#intakePhotos img")).to_be_visible()
    expect(page.locator("#toast.show")).to_be_visible()
    shop.take_in()
    page.locator("#documentList").get_by_role("button", name="View").click()
    expect(shop.dialog("Bill").locator(".photo img")).to_be_visible()


def test_typed_form_is_not_replaced_without_asking(visit, ai):
    ai.answers = [{**AI_ANSWER, "bill_date": "sometime"}]
    shop = visit()
    page = shop.page
    page.fill("#intakeNotes", "half done")
    page.click("#btnUploadToggle")
    page.click("#btnExtract")
    shop.says("Add a photo")
    page.fill("#uploadText", "Dolo 10 strips")
    page.click("#btnExtract")
    shop.dialog("Discard this form?").get_by_role("button", name="Cancel").click()
    expect(page.locator("#intakeNotes")).to_have_value("half done")
    assert not ai.asked
    page.click("#btnExtract")
    shop.dialog("Discard this form?").get_by_role("button", name="Discard").click()
    expect(page.locator("#intakeTitle")).to_have_text("Check and Save")
    page.click("#btnIntakeSave")  # a date that could not be read is asked for, instead of taking today's
    shop.says("Enter the date of the bill")


def test_files_dropped_beside_the_target_do_not_replace_the_app(visit):
    shop = visit()
    prevented = shop.page.evaluate("""() => {
        const event = new DragEvent("drop", { cancelable: true, bubbles: true, dataTransfer: new DataTransfer() });
        document.querySelector("h1").dispatchEvent(event);
        return event.defaultPrevented;
    }""")
    assert prevented
