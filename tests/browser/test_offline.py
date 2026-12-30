"""The service worker: an offline page, the app's own files on the device, and new versions."""
from __future__ import annotations

from playwright.sync_api import expect

from app import assets


def test_offline_page_and_new_version(browser, address, monkeypatch):
    context = browser.new_context()
    page = context.new_page()
    page.goto(address)
    page.evaluate("navigator.serviceWorker.ready.then(() => new Promise((resolve) => setTimeout(resolve, 500)))")
    kept = page.evaluate("caches.keys().then(async (names) => [names, (await (await caches.open(names[0])).keys()).length])")
    assert kept[0] == [f"app-{assets.version()}"] and kept[1] > 25
    expect(page.locator("#updateBar")).to_be_hidden()

    context.set_offline(True)
    page.goto(f"{address}/?tab=stock")
    expect(page.locator("h2")).to_have_text("You are offline")
    assert page.evaluate("getComputedStyle(document.querySelector('.lock-card')).textAlign") == "center"  # the styles are there
    context.set_offline(False)
    page.get_by_role("link", name="Try again").click()
    expect(page.locator("#tab-stock")).to_be_visible()

    # The app is updated on the server while it stays open on the phone.
    old = assets.version()
    monkeypatch.setattr(assets, "version", lambda: "new-version")
    assets.render.cache_clear()
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(page.locator("#updateBar")).to_be_visible()
    page.click("#btnUpdate")
    expect(page.locator("#tab-stock")).to_be_visible()
    assert page.evaluate("document.querySelector('script').src.includes('/new-version/')")
    expect(page.locator("#updateBar")).to_be_hidden()
    assets.render.cache_clear()
    context.close()
    assert old != "new-version"
