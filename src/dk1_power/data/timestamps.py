"""UTC keys, Danish local calendar windows, and DST interval counts.

Internal delivery timestamps are timezone-aware UTC. Europe/Copenhagen is the
market display zone. Energinet JSON timestamps have no numeric offset; the
column name carries the zone. API ``start`` and ``end`` are Danish local
times on complete calendar days, half-open.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from dk1_power.data.errors import Dk1Error

COPENHAGEN = ZoneInfo("Europe/Copenhagen")
HOUR = timedelta(hours=1)
QUARTER = timedelta(minutes=15)

# Verified DK1 price-dataset transition. Revalidated against a bounded
# Elspot request on 7 December 2026: the hour starting 21:00 UTC is present
# and is the last hour inside the local evening window.
ELSPOT_FINAL_HOUR_UTC = datetime(2025, 9, 30, 21, 0, tzinfo=UTC)
DAYAHEAD_FIRST_QUARTER_UTC = datetime(2025, 9, 30, 22, 0, tzinfo=UTC)


class TimestampParseError(Dk1Error):
    """A source timestamp string could not be parsed."""


def parse_source_utc(value: str) -> datetime:
    """Interpret a source UTC field as a timezone-aware UTC instant.

    Naive strings are UTC because the column is a UTC column. An explicit
    offset, which the audited payloads do not use, is converted rather than
    discarded.
    """

    parsed = _parse(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_naive_local(value: str) -> datetime:
    """Parse a Danish local timestamp string without using it as a key."""

    parsed = _parse(value)
    if parsed.tzinfo is None:
        return parsed
    return parsed.astimezone(COPENHAGEN).replace(tzinfo=None)


def wall_time_in_copenhagen(instant: datetime) -> datetime:
    """Naive Europe/Copenhagen wall time of an aware instant.

    Both occurrences of a repeated autumn hour share this wall time. They
    remain distinct instants in UTC. The returned value is not a key.
    """

    if instant.tzinfo is None:
        raise TimestampParseError("UTC instants must be timezone-aware")
    local = instant.astimezone(COPENHAGEN)
    return datetime(
        local.year,
        local.month,
        local.day,
        local.hour,
        local.minute,
        local.second,
        local.microsecond,
    )


def timestamps_consistent(utc_value: str, local_value: str) -> bool:
    """True when the Danish string matches the UTC instant in Europe/Copenhagen."""

    try:
        instant = parse_source_utc(utc_value)
        local = parse_naive_local(local_value)
    except TimestampParseError:
        return False
    return wall_time_in_copenhagen(instant) == local


def format_api_local_midnight(day: date) -> str:
    """Danish local midnight, with no offset, for an API boundary.

    Midnight is unambiguous in Denmark. DST transitions occur at 02:00.
    """

    return f"{day.isoformat()}T00:00"


def danish_calendar_window(start: date, end: date) -> tuple[str, str]:
    """Half-open Danish local calendar window as API ``start`` and ``end``."""

    if start >= end:
        raise ValueError("local end date must be after local start date")
    return format_api_local_midnight(start), format_api_local_midnight(end)


def local_window_to_utc(start: date, end: date) -> tuple[datetime, datetime]:
    """UTC half-open bounds of a Danish local calendar window."""

    if start >= end:
        raise ValueError("local end date must be after local start date")
    start_utc = datetime.combine(start, time.min, tzinfo=COPENHAGEN).astimezone(UTC)
    end_utc = datetime.combine(end, time.min, tzinfo=COPENHAGEN).astimezone(UTC)
    return start_utc, end_utc


def in_half_open(instant: datetime, start: datetime, end: datetime) -> bool:
    """True when ``start <= instant < end``."""

    return start <= instant < end


def expected_utc_interval_starts(local_day: date, step: timedelta) -> list[datetime]:
    """UTC interval starts covering one Danish local calendar day.

    A normal day has 24 hours or 96 quarters. The spring transition has 23
    hours or 92 quarters. The autumn transition has 25 hours or 100 quarters.
    Repeated local hours are kept because the iteration is in UTC.
    """

    if step <= timedelta(0):
        raise ValueError("step must be positive")
    start, end = local_window_to_utc(local_day, local_day + timedelta(days=1))
    cursor = start
    starts: list[datetime] = []
    while cursor < end:
        starts.append(cursor)
        cursor += step
    return starts


def is_hour_start(instant: datetime) -> bool:
    return instant.minute == 0 and instant.second == 0 and instant.microsecond == 0


def is_quarter_start(instant: datetime) -> bool:
    return instant.minute in {0, 15, 30, 45} and instant.second == 0 and instant.microsecond == 0


def hour_start(instant: datetime) -> datetime:
    """UTC hour containing ``instant``, inclusive of that hour's start."""

    if instant.tzinfo is None:
        raise TimestampParseError("UTC instants must be timezone-aware")
    aligned = instant.astimezone(UTC)
    return aligned.replace(minute=0, second=0, microsecond=0)


def quarter_starts_in_hour(hour: datetime) -> tuple[datetime, datetime, datetime, datetime]:
    start = hour_start(hour)
    return (start, start + QUARTER, start + (2 * QUARTER), start + (3 * QUARTER))


def subtract_months(day: date, months: int) -> date:
    """Calendar subtraction used by the settlement revision window."""

    if months < 0:
        raise ValueError("months must be non-negative")
    month_index = day.month - months
    year = day.year
    while month_index <= 0:
        month_index += 12
        year -= 1
    last_day = _days_in_month(year, month_index)
    return date(year, month_index, min(day.day, last_day))


def _days_in_month(year: int, month: int) -> int:
    if month == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, month + 1, 1)
    return (next_month - timedelta(days=1)).day


def _parse(value: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise TimestampParseError("timestamp is empty")
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise TimestampParseError(f"could not parse timestamp {value!r}") from exc
