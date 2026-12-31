"""Sign-in, and looking at a workspace that somebody else has shared. Google is simulated."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from app import sharing
from app.gdrive_client import GoogleDriveClient
from app.security import SESSION_COOKIE
from app.sharing import SharingRegistry
from tests.helpers import bill_for, take_in


@pytest.fixture
def shop(cloud, app, monkeypatch):
    """Asha has stock and one bill. Returns the session cookies of Asha and Ravi."""
    monkeypatch.setattr(sharing, "CACHE_SEC", 0)
    app.state.sharing = SharingRegistry(GoogleDriveClient("client", "secret", "operator-token", root_folder_name="operator"))
    asha, ravi = cloud("asha@example.com"), cloud("ravi@example.com", "ravi-token")
    asha.post("/api/sales", json=bill_for(take_in(asha)))
    return asha.cookies[SESSION_COOKIE], ravi.cookies[SESSION_COOKIE]


def test_share_look_and_stop(visit, shop):
    owner, viewer = visit("/shared", cookie=shop[0]), visit("/shared", cookie=shop[1])
    expect(viewer.page.locator("#sharedList")).to_contain_text("Nobody has shared a workspace with ravi@example.com")
    owner.page.check("#sharingOn")
    owner.page.click("#btnSharingSave")
    owner.says("Enter who may look")
    owner.page.fill("#sharingName", "Asha Medical")
    owner.page.fill("#sharingEmail", "Ravi@example.com")  # without pressing "Add"
    owner.page.click("#btnSharingSave")
    owner.says("can now look")
    expect(owner.page.locator("#sharingState")).to_have_text("Shared")

    page = viewer.page
    page.click("#btnSharedRefresh")
    page.get_by_role("button", name="Asha Medical").click()
    expect(page.locator("#viewerStock")).to_contain_text("Paracetamol 650")
    expect(page.locator("#viewerStock")).not_to_contain_text("Buy rate")
    page.get_by_role("button", name="Where it came from").click()
    expect(viewer.dialog("Paracetamol 650")).to_contain_text("Raj Medical")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Bills").click()
    page.locator("#viewerBills").get_by_role("button", name="View").click()
    bill = viewer.dialog("EB-")
    expect(bill).to_contain_text("Dr Sharma")
    assert bill.get_by_role("button", name="Void").count() == 0
    with page.expect_download():
        bill.get_by_role("button", name="Download PDF").click()
    page.keyboard.press("Escape")

    owner.page.get_by_role("button", name="Remove ravi@example.com").click()
    owner.page.uncheck("#sharingOn")
    owner.page.click("#btnSharingSave")
    owner.says("private")
    page.fill("#viewerBillSearch", "sharma")
    viewer.says("not shared with you")
    expect(page.locator("#viewer")).to_be_hidden()
    assert page.locator("#viewerBills").inner_text() == "" and page.locator("#viewerStock").inner_text() == ""
    expect(page.locator("#sharedList")).to_contain_text("Nobody has shared a workspace")


def test_sign_in_screen(visit, cloud):
    cloud("")
    for path in ("/", "/shared"):
        window = visit(ready=False)
        window.page.goto(f"{window.address}{path}?auth_error=drive_not_allowed")
        expect(window.page.locator("#signInProblem")).to_contain_text("tick the box for Google Drive")
        assert window.page.locator("#btnGoogle").get_attribute("href") == f"/api/auth/google/start?next={path}"
        assert "auth_error" not in window.page.url
        expect(window.page.locator("#app")).to_be_hidden()


def test_sign_in_expires_while_a_form_is_open(visit, shop):
    window = visit(cookie=shop[0])
    page = window.page
    page.fill("#intakeBillNo", "INV-9")
    page.wait_for_timeout(600)
    page.context.clear_cookies()
    page.locator("nav:visible [data-tab=stock]").click()
    expect(page.locator("#signIn")).to_be_visible()
    page.context.add_cookies([{"name": SESSION_COOKIE, "value": shop[0], "url": window.address}])  # signed in again
    window.open()
    expect(page.locator("#intakeBillNo")).to_have_value("INV-9")


def test_signing_out(visit, shop):
    window = visit("/?tab=settings", cookie=shop[0])
    expect(window.page.locator("#syncPill")).to_have_text("Synced")
    window.page.click("#btnSignOut")
    window.dialog("Sign out?").get_by_role("button", name="Sign out").click()
    expect(window.page.locator("#signIn")).to_be_visible()
