"""What people do in the app every day, and what goes wrong while they do it."""
from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from .conftest import DESKTOP, PHONE


@pytest.mark.parametrize("size", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_a_working_day(visit, size):
    shop = visit(size=size)
    page = shop.page
    shop.take_in(free_qty=10)
    shop.tab("stock")
    expect(page.locator("#stockList")).to_contain_text("Azithral 500")
    expect(page.locator("#stockFigures")).to_contain_text("110")

    shop.start_bill(12)
    shop.fill(page.locator("#billLines"), bonus_pct=10)
    page.fill("#billClinic", "City Clinic")
    expect(page.locator("#billTotals .grand")).to_contain_text("₹338.69")
    page.check("#billHasPaid")
    page.fill("#billPaid", "100")
    page.click("#btnBillCreate")
    bill = page.get_by_role("dialog", name=re.compile("EB-"))
    expect(bill).to_contain_text("₹338.69")
    expect(bill).to_contain_text("Part paid")

    bill.get_by_role("button", name="Return goods").click()
    returned = shop.dialog("Goods returned")
    shop.fill(returned, qty=2, reason="unsold")
    returned.get_by_role("button", name="Issue credit note").click()
    shop.says("Credit note CN-")
    expect(bill).to_contain_text("2 returned")

    bill.get_by_role("button", name="+ Payment").click()
    payment = shop.dialog("Payment received")
    expect(payment.locator("[name=amount]")).to_have_value("182.24")
    payment.get_by_role("button", name="Save payment").click()
    shop.says("Payment saved")
    expect(bill.locator(".facts")).to_contain_text("Paid")
    bill.get_by_role("button", name="Close").click()
    assert shop.in_stock() == [100]

    shop.tab("register")
    expect(page.locator("#registerList")).to_contain_text("Dr Mehta • City Clinic")
    shop.tab("analytics")
    expect(page.locator("#monthChart svg")).to_be_visible()
    expect(page.locator("#analyticsFigures")).to_contain_text("₹282.24")
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), "the page can be scrolled sideways"


def test_double_tap_creates_one_bill(visit):
    shop = visit()
    shop.take_in()
    shop.start_bill(5)
    shop.page.evaluate("for (let tap = 0; tap < 4; tap += 1) document.getElementById('btnBillCreate').click()")
    expect(shop.dialog("EB-")).to_be_visible()
    assert len(shop.bills()) == 1 and shop.in_stock() == [95]


def test_answer_lost_on_the_way_back(visit):
    """The bill was saved, but the phone never heard of it. Saving again must not create a second one."""
    shop = visit()
    shop.take_in()
    shop.start_bill(5)

    def lose_the_answer(route):
        route.fetch()
        route.abort()

    shop.page.route("**/api/sales", lose_the_answer)
    shop.page.click("#btnBillCreate")
    shop.says("not saved twice")
    shop.page.unroute("**/api/sales")
    expect(shop.page.locator("#billLines [name=qty]")).to_have_value("5")
    shop.problems.clear()  # the browser reports the lost connection
    shop.page.click("#btnBillCreate")
    expect(shop.dialog("EB-")).to_be_visible()
    assert len(shop.bills()) == 1 and shop.in_stock() == [95]


def test_no_connection_keeps_everything_in_the_form(visit):
    shop = visit()
    shop.take_in()
    shop.start_bill(5)
    shop.page.context.set_offline(True)
    shop.page.click("#btnBillCreate")
    shop.says("There is no connection to the server.")
    shop.page.context.set_offline(False)
    shop.problems.clear()
    expect(shop.page.locator("#billLines [name=qty]")).to_have_value("5")
    shop.page.click("#btnBillCreate")
    expect(shop.dialog("EB-")).to_be_visible()


def test_reload_restores_unfinished_forms(visit):
    shop = visit()
    page = shop.page
    shop.take_in()
    page.fill("#intakeBillNo", "INV-77")
    shop.pick("#intakeLines .span-full", "Azithral 500")
    page.fill("#intakeLines [name=qty]", "40")
    shop.start_bill(7, party="Dr Newman")
    page.fill("#billNotes", "urgent")
    page.wait_for_timeout(600)  # until the draft is written
    shop.open("/?tab=newbill")
    expect(page.locator("#billLines .item-card")).to_have_count(1)
    expect(page.locator("#billLines [name=qty]")).to_have_value("7")
    expect(page.locator("#billLines select")).not_to_have_value("")
    expect(page.locator("#billParty input")).to_have_value("Dr Newman")
    expect(page.locator("#billNotes")).to_have_value("urgent")
    shop.tab("intake")
    expect(page.locator("#intakeBillNo")).to_have_value("INV-77")
    expect(page.locator("#intakeLines [name=qty]")).to_have_value("40")
    page.click("#btnIntakeReset")
    shop.dialog("Discard this form?").get_by_role("button", name="Discard").click()
    expect(page.locator("#intakeBillNo")).to_have_value("")


def test_switching_tabs_keeps_the_lines_of_a_bill(visit):
    shop = visit()
    shop.take_in()
    shop.start_bill(5)
    shop.tab("stock")
    shop.tab("newbill")
    expect(shop.page.locator("#billLines .item-card")).to_have_count(1)
    expect(shop.page.locator("#billLines [name=qty]")).to_have_value("5")
    expect(shop.page.locator("#billTotals .grand")).to_contain_text("₹156.80")


def test_two_people_sell_from_the_same_batch(visit):
    first, second = visit(), visit()
    first.take_in(qty=10)
    second.open()
    first.start_bill(8)
    second.start_bill(8, party="Dr Rao")
    first.page.click("#btnBillCreate")
    expect(first.dialog("EB-")).to_be_visible()
    second.page.click("#btnBillCreate")
    second.says("2")
    expect(second.page.locator("#billLines .hint")).to_contain_text("Only 2 in stock")
    assert first.in_stock() == [2] and len(first.bills()) == 1


def test_correcting_a_batch_while_somebody_sells_from_it(visit):
    first, second = visit(), visit()
    first.take_in(qty=10)
    first.tab("stock")
    first.page.locator("#stockList").get_by_role("button", name="Edit").click()
    edit = first.dialog("Edit Azithral 500")
    second.open()
    second.start_bill(4)
    second.page.click("#btnBillCreate")
    expect(second.dialog("EB-")).to_be_visible()
    first.fill(edit, rack_location="A-2", available_qty=9)
    edit.get_by_role("button", name="Save").click()
    expect(edit.locator("[name=available_qty]")).to_have_value("6")  # what is there now
    assert first.in_stock() == [6]
    first.fill(edit, available_qty=5)
    edit.get_by_role("button", name="Save").click()
    first.says("Batch updated")
    assert first.in_stock() == [5]


def test_changes_from_another_device_appear(visit):
    first, second = visit("/?tab=stock"), visit()
    expect(first.page.locator("#stockList")).to_contain_text("Nothing found")
    second.take_in()
    first.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # the app is opened again
    expect(first.page.locator("#stockList")).to_contain_text("Azithral 500")


def test_editing_a_bill_that_somebody_else_has_changed(visit):
    first, second = visit(), visit()
    first.take_in()
    first.start_bill(5)
    first.page.click("#btnBillCreate")
    first.dialog("EB-").get_by_role("button", name="Edit").click()
    mine = first.dialog("Edit EB-")
    second.open("/?tab=register")
    second.page.locator("#registerList").get_by_role("button", name="View").click()
    second.dialog("EB-").get_by_role("button", name="Edit").click()
    theirs = second.dialog("Edit EB-")
    for shop, dialog, qty in ((second, theirs, 6), (first, mine, 9)):
        shop.fill(dialog, qty=qty, reason="counted again")
        dialog.get_by_role("button", name="Save changes").click()
    second.says("Changes saved")
    first.says("changed")
    assert first.in_stock() == [94]


def test_mistakes_are_explained_next_to_the_field(visit):
    shop = visit()
    page = shop.page
    page.click("#btnIntakeSave")
    shop.says("stockist")
    shop.take_in()
    shop.start_bill("")
    page.click("#btnBillCreate")
    shop.says("Enter the quantity of Azithral 500")
    assert page.evaluate("document.activeElement.name") == "qty"
    shop.fill(page.locator("#billLines"), qty=1, ptr=40)
    expect(page.locator("#billLines .hint")).to_contain_text("higher than the MRP")
    page.click("#btnBillCreate")
    shop.says("MRP")
    shop.fill(page.locator("#billLines"), ptr=30)
    page.check("#billHasPaid")
    page.click("#btnBillCreate")
    shop.says("how much the party has paid")
    page.click("#btnBillFull")
    expect(page.locator("#billPaid")).to_have_value("33.6")
    page.fill("#billPaid", "50")
    page.click("#btnBillCreate")
    question = shop.dialog("More than the total?")
    question.get_by_role("button", name="Cancel").click()
    assert shop.bills() == []
    page.click("#btnBillCreate")
    question.get_by_role("button", name="The party really paid this").click()
    expect(shop.dialog("EB-")).to_contain_text("₹16.40")  # to be paid back


def test_same_supplier_bill_twice(visit):
    shop = visit()
    page = shop.page
    for _ in range(2):
        shop.tab("intake")
        page.fill("#intakeBillNo", "INV-1")
        if not shop.in_stock():
            shop.take_in()
            continue
        shop.pick("#intakeCompany", "Cipla")
        shop.pick("#intakeStockist", "Sharma Agency")
        shop.pick("#intakeLines .span-full", "Azithral 500")
        shop.fill(page.locator("#intakeLines"), batch_no="AZ2", expiry_date="05/2035", qty=10, purchase_rate=20)
        page.click("#btnIntakeSave")
    question = shop.dialog("This bill is already saved")
    question.get_by_role("button", name="Cancel").click()
    assert shop.in_stock() == [100]
    page.click("#btnIntakeSave")
    question.get_by_role("button", name="Add it again").click()
    expect(page.locator("#intakeBillNo")).to_have_value("")  # the message of the first time may still be there
    assert sorted(shop.in_stock()) == [10, 100]


def test_names_are_never_taken_for_html(visit):
    shop = visit()
    page = shop.page
    nasty = '<img src=x onerror="document.title=1">"\'&amp;'
    shop.take_in(nasty, batch_no="<b>1</b>")
    shop.start_bill(1, party=nasty)
    page.click("#btnBillCreate")
    expect(shop.dialog("EB-")).to_contain_text(nasty)
    shop.dialog("EB-").get_by_role("button", name="Close").click()
    for tab in ("stock", "register", "analytics", "settings", "newbill"):
        shop.tab(tab)
        page.wait_for_timeout(150)
    assert page.locator("img[src=x], b:text('1')").count() == 0 and page.title() == "Inventory Manager"


def test_leaving_a_dialog(visit):
    shop = visit()
    page = shop.page
    shop.take_in()
    shop.tab("stock")
    page.locator("#stockList").get_by_role("button", name="Edit").click()
    edit = shop.dialog("Edit Azithral 500")
    page.keyboard.press("Escape")
    expect(edit).to_have_count(0)  # nothing was typed, so nothing is asked
    page.locator("#stockList").get_by_role("button", name="Edit").click()
    shop.fill(edit, rack_location="B-7")
    page.mouse.click(5, 5)
    shop.dialog("Discard your changes?").get_by_role("button", name="Cancel").click()
    expect(edit.locator("[name=rack_location]")).to_have_value("B-7")
    page.keyboard.press("Escape")
    shop.dialog("Discard your changes?").get_by_role("button", name="Discard").click()
    expect(edit).to_have_count(0)


def test_figures_lead_to_what_they_stand_for(visit):
    shop = visit()
    page = shop.page
    shop.take_in()
    shop.start_bill(5)
    page.fill("#billDate", "2026-01-15")
    page.click("#btnBillCreate")
    shop.dialog("EB-").get_by_role("button", name="Close").click()
    shop.tab("register")
    page.select_option("#registerPeriod", "last-month")
    expect(page.locator("#registerList")).to_contain_text("No bills found")
    shop.tab("intake")
    expect(page.locator("#kpiDue")).to_have_text("₹156.80")
    page.locator(".stat-card", has=page.locator("#kpiDue")).click()
    expect(page.locator("#registerFigures")).to_contain_text("₹156.80")
    expect(page.locator("#registerPeriod")).to_have_value("all")
    page.go_back()
    expect(page.locator("#tab-intake")).to_be_visible()


def test_start_without_server(visit):
    shop = visit(ready=False)
    shop.page.route("**/api/meta", lambda route: route.fulfill(status=503, json={"detail": "Google Drive does not answer.", "code": "storage_unavailable"}))
    shop.page.goto(shop.address)
    expect(shop.page.locator("#startProblemText")).to_have_text("Google Drive does not answer.")
    shop.page.unroute("**/api/meta")
    shop.page.click("#btnStartAgain")
    expect(shop.page.locator("#intakeCard")).to_be_visible()
