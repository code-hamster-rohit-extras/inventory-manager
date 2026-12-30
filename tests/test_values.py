"""Text, numbers, dates and expiries as people and printers really write them."""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app import clock
from app.domain import values
from app.domain.billing import credit_for_return, gst_summary, line_amounts
from app.errors import InvalidInput


@pytest.mark.parametrize("printed", [
    "05/2027", "05/27", "5/27", "05-2027", "2027-05", "2027/05", "May 2027", "MAY-27", "MAY2027", "may, 2027", "31/05/2027", "31-05-2027",
    "31.05.2027", "2027-05-31", "2027-05-31T00:00:00", "30-MAY-2027", "0527", "052027", "202705", "31052027", "Exp 05/27", "EXP: MAY 2027",
    "Use before 05/2027", " 05 / 2027 ",
])
def test_expiry_formats(printed):
    assert values.parse_expiry(printed) == "2027-05"


@pytest.mark.parametrize("printed", ["13/2027", "2027-13", "00/2027", "0000-05", "soon", "N/A", "12", "5", "05/3027", "99/99/9999", "1/2/3/4", "मई"])
def test_unreadable_expiry_is_refused(printed):
    assert values.parse_expiry(printed) is None
    with pytest.raises(InvalidInput, match="MM/YYYY"):
        values.require_expiry(printed)


def test_stock_may_be_sold_until_the_last_day_of_the_month():
    assert values.expiry_status("2027-05", date(2027, 5, 31)) == "NEAR_EXPIRY"
    assert values.expiry_status("2027-05", date(2027, 6, 1)) == "EXPIRED"
    assert values.expiry_status("2027-12", date(2027, 5, 31)) == "OK"
    assert values.expiry_status("", date(2027, 5, 31)) == "UNKNOWN"
    assert values.expiry_month_end("2028-02") == date(2028, 2, 29)


@pytest.mark.parametrize(("printed", "expected"), [
    ("2026-10-04", "2026-10-04"), ("04/10/2026", "2026-10-04"), ("4-10-26", "2026-10-04"), ("04.10.2026", "2026-10-04"), ("4 Oct 2026", "2026-10-04"),
    ("4th October 2026", "2026-10-04"), ("Oct 4, 2026", "2026-10-04"), ("10/25/2026", "2026-10-25"), ("20261004", "2026-10-04"), ("04102026", "2026-10-04"),
    ("2026-10-04T10:30:00", "2026-10-04"), ("31/02/2026", None), ("yesterday", None), ("2026", None), ("", None), ("0000-01-01", None),
])
def test_date_formats(printed, expected):
    assert values.parse_date(printed) == expected


def test_blank_date_is_today_in_india_not_in_utc(monkeypatch):
    from datetime import UTC, datetime

    class EarlyMorning(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 31, 20, 0, tzinfo=UTC).astimezone(tz)  # 01:30 on 1 January in India

    monkeypatch.setattr(clock, "datetime", EarlyMorning)
    assert values.require_date("") == "2027-01-01"


def test_date_far_in_the_future_is_a_typing_mistake():
    with pytest.raises(InvalidInput, match="Check the year"):
        values.require_date("01/01/2062")


@pytest.mark.parametrize(("text", "number"), [
    ("Rs. 1,234.50", 1234.5), ("12%", 12), ("1,00,000", 100000), (" 7 ", 7), ("-3.5", -3.5), (".5", 0.5), ("free", 0), (None, 0), (12.5, 12.5), (float("nan"), 0),
])
def test_numbers_read_from_print(text, number):
    assert values.read_number(text) == number


@pytest.mark.parametrize("value", ["abc", "1,200", float("inf"), "nan", -1, 10**10, [], "1e400"])
def test_bad_amounts_are_refused(value):
    with pytest.raises(InvalidInput):
        values.parse_money(value)


@given(st.decimals(min_value=-10**7, max_value=10**7, places=6, allow_nan=False))
def test_rounding_is_what_a_calculator_shows(number):
    exact = Decimal(repr(float(number))).quantize(Decimal("0.01"), ROUND_HALF_UP)
    assert Decimal(str(values.round_money(float(number)))) == exact


@pytest.mark.parametrize("value", [None, "", "x", float("nan"), float("inf"), 1e300, {}, "12"])
def test_stored_values_can_never_break_a_page(value):
    assert abs(values.round_money(value)) <= 1e15
    assert abs(values.round_qty(value)) <= 1e15


def test_text_that_cannot_be_stored_is_cleaned():
    assert values.clean_text("  Dolo\x00 650\ud83d\u200b ") == "Dolo 650"
    assert values.clean_name("Dolo \n  650") == "Dolo 650"
    assert values.normalize_text("DOLO  650") == values.normalize_text("dolo 650")
    assert values.slugify("Dr. राव / Clinic") == "Dr-Clinic"
    assert values.slugify("राव") == "NA"


# ---------- Bill arithmetic ----------

amounts = st.floats(0, 5000, allow_nan=False).map(lambda number: round(number, 2))
percents = st.floats(0, 100, allow_nan=False).map(lambda number: round(number, 2))


@given(st.floats(0.001, 5000).map(lambda number: round(number, 3)), amounts, percents, percents, percents)
def test_printed_line_adds_up(qty, ptr, bonus, discount, gst):
    line = {key: Decimal(str(value)) for key, value in line_amounts(qty, ptr, bonus, discount, gst).items()}
    assert line["gross"] - line["bonus_amount"] - line["discount_amount"] == line["taxable_amount"]
    assert line["taxable_amount"] + line["tax_amount"] == line["line_total"]
    assert all(value >= 0 and value == value.quantize(Decimal("0.01")) for value in line.values())


@given(st.lists(st.integers(1, 20), min_size=1, max_size=6), amounts)
def test_returning_everything_in_parts_credits_exactly_the_line(parts, total):
    returned, credited = 0.0, 0.0
    for part in parts:
        credit = credit_for_return(total, sum(parts), returned, credited, part)
        returned, credited = returned + part, values.round_money(credited + credit)
        assert 0 <= credited <= total
    assert credited == total


def test_gst_summary_splits_tax_within_the_state_only():
    lines = [{"gst_pct": 12, **line_amounts(1, 100.10, 0, 0, 12)}, {"gst_pct": 12, **line_amounts(1, 0.10, 0, 0, 12)}, {"gst_pct": 5, **line_amounts(2, 10, 0, 0, 5)}]
    within = gst_summary(lines, "INTRA")
    assert [row["gst_pct"] for row in within] == [5, 12]
    assert all(values.round_money(row["cgst"] + row["sgst"]) == row["total_tax"] and row["igst"] == 0 for row in within)
    between = gst_summary(lines, "INTER")
    assert all(row["igst"] == row["total_tax"] and row["cgst"] == 0 for row in between)
