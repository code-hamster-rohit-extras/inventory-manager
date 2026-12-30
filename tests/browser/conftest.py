"""The app in a real browser. Needs ``pip install playwright`` and Edge, Chrome or Playwright's own Chromium."""
from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterator

import pytest

pytest.importorskip("playwright.sync_api")

import uvicorn
from playwright.sync_api import Browser, BrowserContext, Error, Page, expect, sync_playwright

from app.security import SESSION_COOKIE

DESKTOP, PHONE = {"width": 1280, "height": 900}, {"width": 390, "height": 844}
# The browser itself reports every refused request; the tests look at what the user is told instead.
_EXPECTED = re.compile(r"Failed to load resource: the server responded with a status of (400|401|403|404|409|503)")

expect.set_options(timeout=5000)


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        for channel in (None, "msedge", "chrome"):
            try:
                opened = playwright.chromium.launch(channel=channel)
                break
            except Error:
                continue
        else:
            pytest.skip("no browser found; run: playwright install chromium")
        yield opened
        opened.close()


@pytest.fixture
def address(app) -> Iterator[str]:
    """The running app."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    thread.join(5)


class Shop:
    """What a person does in the app, in terms of what they see."""

    def __init__(self, page: Page, address: str, problems: list[str]) -> None:
        self.page, self.address, self.problems = page, address, problems

    def open(self, path: str = "/") -> Shop:
        self.page.goto(self.address + path)
        expect(self.page.locator("#app")).to_be_visible()
        return self

    def tab(self, name: str) -> None:
        self.page.locator(f"[data-tab={name}]:visible").first.click()
        expect(self.page.locator(f"#tab-{name}")).to_be_visible()

    def says(self, text: str) -> None:
        expect(self.page.locator("#toast.show")).to_contain_text(text)

    def dialog(self, title: str):
        return self.page.get_by_role("dialog", name=title)

    def pick(self, field: str, name: str, *, new: bool = False) -> None:
        """Choose a name from a list, or type a new one."""
        label = self.page.locator(field)
        if new:
            label.locator("select").select_option(index=label.locator("option").count() - 1)
            label.locator("input").fill(name)
        else:
            label.locator("select").select_option(label=name)

    def fill(self, card, **values: object) -> None:
        for name, value in values.items():
            card.locator(f"[name={name}]").fill(str(value))

    def take_in(self, product: str = "Azithral 500", **values: object) -> None:
        """Enter a supplier's bill with one product by hand and save it."""
        self.tab("intake")
        self.pick("#intakeCompany", "Cipla", new=not self.knows("companies", "Cipla"))
        self.pick("#intakeStockist", "Sharma Agency", new=not self.knows("stockists", "Sharma Agency"))
        self.pick("#intakeLines .span-full", product, new=not self.knows("products", product))
        line = {"batch_no": "AZ1", "expiry_date": "05/2035", "qty": 100, "purchase_rate": 20, "mrp": 35, "sale_rate": 28, "gst_pct": 12, **values}
        self.fill(self.page.locator("#intakeLines"), **line)
        self.page.click("#btnIntakeSave")
        self.says("Saved.")

    def knows(self, table: str, name: str) -> bool:
        rows = self.page.request.get(f"{self.address}/api/meta").json()[table]
        return any(row.get("name", row.get("canonical_name")) == name for row in rows)

    def start_bill(self, qty: object, party: str = "Dr Mehta") -> None:
        """Fill in a bill for the first batch of the only stockist."""
        self.tab("newbill")
        self.page.select_option("#billStockist", label="Sharma Agency")
        self.pick("#billParty", party, new=not self.knows("parties", party))
        line = self.page.locator("#billLines .item-card").first
        line.locator("select").select_option(index=1)
        line.locator("[name=qty]").fill(str(qty))

    def bills(self) -> list[dict]:
        return self.page.request.get(f"{self.address}/api/sales").json()["bills"]

    def in_stock(self) -> list[float]:
        groups = self.page.request.get(f"{self.address}/api/inventory?include_zero=true").json()
        return [lot["available_qty"] for group in groups for lot in group["lots"]]


@pytest.fixture
def visit(browser, address) -> Iterator:
    """``visit()`` opens the app in a new browser window of its own. Mistakes in the scripts fail the test."""
    contexts: list[BrowserContext] = []
    problems: list[str] = []

    def open_window(path: str = "/", size: dict[str, int] = DESKTOP, cookie: str = "", ready: bool = True) -> Shop:
        phone = size["width"] < 600
        context = browser.new_context(viewport=size, has_touch=phone, is_mobile=phone, service_workers="block")
        contexts.append(context)
        if cookie:
            context.add_cookies([{"name": SESSION_COOKIE, "value": cookie, "url": address}])
        page = context.new_page()
        page.set_default_timeout(5000)
        page.set_default_navigation_timeout(20_000)  # several browsers may start at once
        page.on("pageerror", lambda error: problems.append(f"{error}\n{error.stack}"))
        page.on("console", lambda message: problems.append(message.text) if message.type == "error" and not _EXPECTED.search(message.text) else None)
        shop = Shop(page, address, problems)
        if ready:
            shop.open(path)
        return shop

    yield open_window
    for context in contexts:
        context.close()
    assert not problems, "\n".join(problems)
