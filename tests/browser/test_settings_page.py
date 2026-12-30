"""Business details, lists, backups, and the state of the sync."""
from __future__ import annotations

import json
from pathlib import Path

from playwright.sync_api import expect


def test_lists_can_be_filled_and_corrected(visit):
    shop = visit("/?tab=settings")
    page = shop.page
    page.get_by_role("button", name="+ Company").click()
    form = shop.dialog("Add a company")
    for name in ("Cipla", "Sun Pharma"):  # the form stays open for the next one
        form.locator("[name=name]").fill(name)
        form.get_by_role("button", name="Add").click()
        shop.says(f"{name} is added")
        expect(form.locator("[name=name]")).to_have_value("")
    form.get_by_role("button", name="Close").click()

    page.locator("#companyList summary", has_text="Sun Pharma").click()
    page.locator("#companyList").get_by_role("button", name="+ Product").click()
    form = shop.dialog("Add a product")
    expect(form.locator("[name=company_id] option:checked")).to_have_text("Sun Pharma")
    shop.fill(form, name="Volini", hsn_code="3004")
    form.get_by_role("button", name="Add").click()
    form.get_by_role("button", name="Close").click()
    expect(page.locator("#companyList")).to_contain_text("Volini")  # the group stays open

    page.get_by_role("button", name="+ Party").click()
    form = shop.dialog("Add a party")
    shop.fill(form, name="Dr Rao", gstin="wrong")
    form.get_by_role("button", name="Add").click()
    shop.says("not a valid GSTIN")
    shop.fill(form, gstin="27abcde1234f1z5")
    form.get_by_role("button", name="Add").click()
    form.get_by_role("button", name="Close").click()
    expect(page.locator("#partyList")).to_contain_text("GSTIN 27ABCDE1234F1Z5")
    page.locator("#partyList").get_by_role("button", name="Edit").click()
    form = shop.dialog("Edit Dr Rao")
    shop.fill(form, name="Dr S. Rao")
    form.get_by_role("button", name="Save").click()
    expect(page.locator("#partyList")).to_contain_text("Dr S. Rao")

    page.fill("#catalogSearch", "volini")
    expect(page.locator("#companyList summary")).to_have_count(1)
    expect(page.locator("#partyList")).to_contain_text("Nothing found")
    page.fill("#catalogSearch", "")
    page.locator("#partyList").get_by_role("button", name="Delete").click()
    shop.dialog("Delete Dr S. Rao?").get_by_role("button", name="Delete").click()
    expect(page.locator("#partyList")).to_contain_text("No parties yet")
    page.locator("#companyList").get_by_role("button", name="Delete").first.click()
    shop.dialog("Delete Sun Pharma?").get_by_role("button", name="Delete").click()
    shop.says("used in products")


def test_unsaved_business_details_survive_changes_elsewhere(visit):
    shop = visit("/?tab=settings")
    page = shop.page
    page.fill("#businessName", "Asha Medical")
    page.get_by_role("button", name="+ Stockist").click()
    form = shop.dialog("Add a stockist")
    shop.fill(form, name="Raj")
    form.get_by_role("button", name="Add").click()
    shop.says("Raj is added")
    form.get_by_role("button", name="Close").click()
    expect(page.locator("#stockistList")).to_contain_text("Raj")
    expect(page.locator("#businessName")).to_have_value("Asha Medical")
    page.fill("#businessGstin", "27abcde1234f1z5")
    page.click("#btnBusinessSave")
    shop.says("Saved")
    expect(page.locator("#businessGstin")).to_have_value("27ABCDE1234F1Z5")


def test_backup_and_going_back_to_it(visit, tmp_path):
    shop = visit()
    page = shop.page
    shop.take_in(qty=10)
    shop.tab("settings")
    with page.expect_download() as download:
        page.click("#btnBackup")
    backup = tmp_path / download.value.suggested_filename
    download.value.save_as(backup)
    assert json.loads(Path(backup).read_text("utf-8"))["stock_lots"]
    shop.start_bill(4)
    page.click("#btnBillCreate")
    shop.dialog("EB-").get_by_role("button", name="Close").click()
    assert shop.in_stock() == [6]

    shop.tab("settings")
    page.click("#btnRestore")
    choice = shop.dialog("Go back to a backup")
    choice.locator("[type=file]").set_input_files(backup)
    shop.dialog("Replace all data?").get_by_role("button", name="Replace").click()
    shop.says("Done: 1 products, 1 batches and 0 bills")
    assert shop.in_stock() == [10]
    page.click("#btnRestore")  # and undo that, with the copy that was made before
    choice.get_by_role("button", name="Go back to this").first.click()
    shop.dialog("Replace all data?").get_by_role("button", name="Replace").click()
    shop.says("1 bills")
    assert shop.in_stock() == [6]
    page.click("#btnRestore")
    choice.locator("[type=file]").set_input_files({"name": "x.json", "mimeType": "application/json", "buffer": b"{}"})
    shop.dialog("Replace all data?").get_by_role("button", name="Replace").click()
    shop.says("not a complete backup")


def test_downloads_report_errors_instead_of_leaving_the_app(visit):
    shop = visit("/?tab=register")
    page = shop.page
    page.route("**/api/sales/export/csv**", lambda route: route.fulfill(status=503, json={"detail": "Google Drive does not answer."}))
    page.click("#btnRegisterCsv")
    shop.says("Google Drive does not answer.")
    page.unroute("**/api/sales/export/csv**")
    with page.expect_download() as download:
        page.click("#btnRegisterCsv")
    assert download.value.suggested_filename.startswith("sale_register_")
