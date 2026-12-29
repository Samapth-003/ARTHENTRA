"""Time rules. All release-time logic lives here so that it cannot drift."""

from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")


def end_of_day_ist(day: date) -> datetime:
    """The conservative release-time rule.

    When a source gives only a publication *date*, the document is treated as
    available from 23:59:59 IST on that date. A cutoff given as a date means the end
    of that date, so a cutoff of 23 December excludes a 24 December release and a
    cutoff of 24 December includes it.
    """
    return datetime.combine(day, time(23, 59, 59), tzinfo=IST)


def as_cutoff(value: date | datetime | None) -> datetime:
    if value is None:
        return datetime.now(tz=IST)
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=IST)
    return end_of_day_ist(value)


def month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def add_months(day: date, months: int) -> date:
    """Month-end to month-end arithmetic."""
    index = day.year * 12 + day.month - 1 + months
    return month_end(index // 12, index % 12 + 1)


def months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month


def period_label(end: date, frequency: str) -> str:
    if frequency == "quarterly":
        fy = end.year + (1 if end.month > 3 else 0)
        quarter = {6: 1, 9: 2, 12: 3, 3: 4}.get(end.month)
        return f"Q{quarter} FY{fy % 100:02d}" if quarter else end.strftime("%b %Y")
    if frequency == "annual":
        fy = end.year + (1 if end.month > 3 else 0)
        return f"FY{fy % 100:02d}"
    return end.strftime("%b %Y")


def iso_utc(moment: datetime) -> datetime:
    """Naive UTC for storage; SQLite has no time zone type."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=IST)
    return moment.astimezone(UTC).replace(tzinfo=None)


def from_storage(moment: datetime | None) -> datetime | None:
    return None if moment is None else moment.replace(tzinfo=UTC).astimezone(IST)


__all__ = [
    "IST",
    "UTC",
    "add_months",
    "as_cutoff",
    "end_of_day_ist",
    "from_storage",
    "iso_utc",
    "month_end",
    "months_between",
    "period_label",
    "timedelta",
]
