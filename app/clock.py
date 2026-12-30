"""Time helpers.

Timestamps are stored in UTC. Business dates (bill date, expiry checks, "this month") use the shop's
own timezone, because serverless hosts run on UTC and would be a day behind until 05:30 in India.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

from .config import APP_TIMEZONE

_IST = timezone(timedelta(hours=5, minutes=30), "IST")


def _load_timezone(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except Exception:  # Windows ships no timezone database; India has a fixed offset
        return _IST


BUSINESS_TZ = _load_timezone(APP_TIMEZONE)


def utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def business_now() -> datetime:
    return datetime.now(BUSINESS_TZ)


def today() -> date:
    return business_now().date()


def stamp() -> str:
    """Local wall-clock time for printed documents."""
    return business_now().strftime("%d-%m-%Y %H:%M")


def business_date_of(iso_timestamp: str | None) -> date | None:
    """Business date of a stored UTC timestamp, or None when it is unreadable."""
    try:
        moment = datetime.fromisoformat(str(iso_timestamp or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(BUSINESS_TZ).date()
