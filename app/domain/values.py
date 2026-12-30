"""Text, number, date and expiry handling shared by every part of the app."""
from __future__ import annotations

import math
import re
import unicodedata
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from .. import clock
from ..errors import InvalidInput

MAX_QTY = 10_000_000
MAX_MONEY = 1_000_000_000
NEAR_EXPIRY_DAYS = 90
_DISPLAY_LIMIT = 1e15  # keeps absurd legacy values finite so that one bad lot cannot break a page
_MIN_YEAR, _MAX_YEAR = 1990, 2100

# Control codes and characters that nobody can see: soft hyphens, zero-width spaces, writing direction marks.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u00ad\u200b\u2028-\u202e\u2060\u2066-\u2069\ufeff]")
_CANONICAL_EXPIRY = re.compile(r"^(\d{4})-(\d{2})$")
_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
            ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
            ("oct", "october"), ("nov", "november"), ("dec", "december"),
        ),
        start=1,
    )
    for name in names
}
_EXPIRY_NOISE = {"e", "exp", "expiry", "expires", "expiration", "date", "dt", "use", "best", "before", "by", "till", "upto"}


# ---------- Text ----------

def clean_text(value: Any) -> str:
    """Trim and drop characters that cannot be stored, printed or shown (control codes, half emoji)."""
    text = "" if value is None else str(value)
    text = text.encode("utf-8", "ignore").decode("utf-8")
    return _CONTROL_CHARS.sub("", unicodedata.normalize("NFC", text)).strip()


def clean_name(value: Any) -> str:
    return re.sub(r"\s+", " ", clean_text(value))


def normalize_text(value: Any) -> str:
    """Key used to decide that two names are the same."""
    return clean_name(value).lower()


def normalize_batch(value: Any) -> str:
    return re.sub(r"\s+", "", clean_text(value)).upper()


def slugify(value: Any, max_len: int = 28) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", clean_text(value)).strip("-")
    return slug[:max_len].strip("-") or "NA"


# ---------- Numbers ----------

def _finite(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if math.isnan(number):
        return default
    return max(min(number, _DISPLAY_LIMIT), -_DISPLAY_LIMIT)


def _round_half_up(number: float, places: int) -> float:
    """Round the way a shopkeeper does (0.125 -> 0.13), unlike Python's round()."""
    scaled = abs(number) * 10**places
    if scaled < 1e12 and abs(scaled - math.floor(scaled) - 0.5) > 1e-4:
        rounded = round(number, places)  # not close to a tie: the fast path gives the same answer
    else:
        rounded = float(Decimal(repr(number)).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP))
    return rounded + 0.0  # turns -0.0 into 0.0


def round_money(value: Any, default: float = 0.0) -> float:
    """Two-decimal amount. Never raises: use parse_money() to check user input."""
    return _round_half_up(_finite(value, default), 2)


def round_qty(value: Any, default: float = 0.0) -> float:
    return _round_half_up(_finite(value, default), 3)


def _parse_number(value: Any, label: str, places: int, minimum: float, maximum: float) -> float:
    if value is None or value == "":
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise InvalidInput(f"{label} must be a number.") from None
    if not math.isfinite(number):
        raise InvalidInput(f"{label} must be a normal number.")
    if number < minimum:
        raise InvalidInput(f"{label} cannot be negative." if minimum == 0 else f"{label} cannot be below {qty_text(minimum)}.")
    if number > maximum:
        raise InvalidInput(f"{label} is too large (maximum {qty_text(maximum)}).")
    return _round_half_up(number, places)


def parse_money(value: Any, label: str = "Amount") -> float:
    return _parse_number(value, label, 2, 0, MAX_MONEY)


def parse_qty(value: Any, label: str = "Quantity", minimum: float = 0) -> float:
    return _parse_number(value, label, 3, minimum, MAX_QTY)


def parse_percent(value: Any, label: str) -> float:
    number = _parse_number(value, label, 2, 0, MAX_MONEY)
    if number > 100:
        raise InvalidInput(f"{label} must be between 0 and 100.")
    return number


def read_number(value: Any) -> float:
    """Best-effort number from printed text such as "Rs. 1,234.50" or "12%"; 0 when there is none."""
    if isinstance(value, (int, float)):
        return _finite(value, 0.0)
    match = re.search(r"-?\d[\d,]*(?:\.\d+)?|-?\.\d+", str(value or ""))
    return _finite(match.group(0).replace(",", ""), 0.0) if match else 0.0


def qty_text(value: Any) -> str:
    """A quantity or percentage without trailing zeros: 5, 2.5, 1250000."""
    text = f"{round_qty(value):.3f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def money_text(value: Any) -> str:
    """Two decimals and Indian digit grouping: 12,34,567.50."""
    amount = round_money(value)
    whole, paise = f"{abs(amount):.2f}".split(".")
    lakhs = re.sub(r"(?<=\d)(?=(?:\d\d)+$)", ",", whole[:-3])
    return f"{'-' if amount < 0 else ''}{lakhs}{',' if lakhs else ''}{whole[-3:]}.{paise}"


def rupees(value: Any) -> str:
    return f"Rs. {money_text(value)}"


# ---------- Dates ----------

def _full_year(token: str) -> int:
    return int(token) + 2000 if len(token) <= 2 else int(token)


def _tokens(value: Any) -> list[str]:
    text = re.sub(r"[T\s]\d{1,2}:\d{2}.*$", "", clean_text(value)).lower()
    return re.findall(r"[a-z]+|\d+", re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", text))


def _split_day_month_year(tokens: list[str]) -> tuple[int, int, int] | None:
    """(year, month, day) from three tokens. Indian order (day first) unless that is impossible."""
    words = [i for i, token in enumerate(tokens) if token in _MONTHS]
    if len(tokens) != 3 or len(words) > 1:
        return None
    if words:
        month = _MONTHS[tokens[words[0]]]
        first, second = (tokens[i] for i in range(3) if i != words[0])
        year, day = (first, second) if len(first) == 4 else (second, first)
        return _full_year(year), month, int(day)
    if len(tokens[0]) == 4:
        return int(tokens[0]), int(tokens[1]), int(tokens[2])
    first, second, year = int(tokens[0]), int(tokens[1]), _full_year(tokens[2])
    return (year, first, second) if second > 12 >= first else (year, second, first)


def parse_date(value: Any) -> str | None:
    """ISO date from the usual ways of writing one, or None when it is not a real date."""
    tokens = _tokens(value)
    if any(not token.isdigit() and token not in _MONTHS for token in tokens):
        return None
    if len(tokens) == 1 and len(tokens[0]) == 8:
        digits = tokens[0]
        tokens = [digits[:4], digits[4:6], digits[6:]] if digits[:2] in ("19", "20") else [digits[:2], digits[2:4], digits[4:]]
    parts = _split_day_month_year(tokens)
    if parts is None or not _MIN_YEAR <= parts[0] <= _MAX_YEAR:
        return None
    try:
        return date(*parts).isoformat()
    except ValueError:
        return None


def require_date(value: Any, label: str = "Date") -> str:
    """ISO date from user input; blank means today."""
    if not clean_text(value):
        return clock.today().isoformat()
    parsed = parse_date(value)
    if parsed is None:
        raise InvalidInput(f"{label} '{clean_text(value)[:40]}' is not a valid date. Use DD/MM/YYYY.")
    if date.fromisoformat(parsed) > clock.today() + timedelta(days=366):
        raise InvalidInput(f"{label} {parsed} is more than a year ahead. Check the year.")
    return parsed


# ---------- Expiry ----------

def _year_month(year: int, month: int) -> str | None:
    return f"{year:04d}-{month:02d}" if 1 <= month <= 12 and _MIN_YEAR <= year <= _MAX_YEAR else None


def _expiry_from_digits(digits: str) -> str | None:
    """Expiry printed without separators: MMYY, MMYYYY, YYYYMM, DDMMYY, YYYYMMDD or DDMMYYYY."""
    layouts = {
        4: ((2, 4, 0, 2),),
        6: ((0, 4, 4, 6), (2, 6, 0, 2), (4, 6, 2, 4)),
        8: ((0, 4, 4, 6), (4, 8, 2, 4)),
    }
    for y1, y2, m1, m2 in layouts.get(len(digits), ()):
        if found := _year_month(_full_year(digits[y1:y2]), int(digits[m1:m2])):
            return found
    return None


def parse_expiry(value: Any) -> str | None:
    """Canonical ``YYYY-MM`` for any common way of printing an expiry, or None if it is unreadable."""
    tokens = [token for token in _tokens(value) if token not in _EXPIRY_NOISE]
    if any(not token.isdigit() and token not in _MONTHS for token in tokens):
        return None
    if len(tokens) == 1:
        return _expiry_from_digits(tokens[0]) if tokens[0].isdigit() else None
    if len(tokens) == 2:
        first, second = tokens
        if first in _MONTHS and second.isdigit():
            return _year_month(_full_year(second), _MONTHS[first])
        if second in _MONTHS and first.isdigit():
            return _year_month(_full_year(first), _MONTHS[second])
        if not (first.isdigit() and second.isdigit()):
            return None
        year, month = (first, second) if len(first) == 4 else (second, first)
        return _year_month(_full_year(year), int(month))
    parts = _split_day_month_year(tokens)
    if parts is None or not 1 <= parts[2] <= 31:
        return None
    return _year_month(parts[0], parts[1])


def require_expiry(value: Any, label: str = "Expiry") -> str:
    """Canonical expiry from user input. Blank is allowed (some goods have none); gibberish is not."""
    text = clean_text(value)
    if not text:
        return ""
    parsed = parse_expiry(text)
    if parsed is None:
        raise InvalidInput(f"{label} '{text[:40]}' is not a date I can read. Use MM/YYYY, for example 05/2027.")
    return parsed


def expiry_month_end(expiry: str | None) -> date | None:
    """Last day on which stock with this canonical expiry may be sold."""
    match = _CANONICAL_EXPIRY.match(expiry or "")
    if not match:
        return None
    year, month = int(match.group(1)), int(match.group(2))
    if not (1 <= month <= 12 and _MIN_YEAR <= year <= _MAX_YEAR):
        return None
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


def expiry_status(expiry: str | None, as_of: date | None = None) -> str:
    last_day = expiry_month_end(expiry)
    if last_day is None:
        return "UNKNOWN"
    days_left = (last_day - (as_of or clock.today())).days
    if days_left < 0:
        return "EXPIRED"
    return "NEAR_EXPIRY" if days_left <= NEAR_EXPIRY_DAYS else "OK"
