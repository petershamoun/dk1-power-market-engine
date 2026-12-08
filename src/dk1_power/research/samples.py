"""Sample windows, missing delivery hours, and figure captions.

Counts come from the frame that is passed in. A partial year is labelled and
is not annualised. Missing hours stay on the UTC clock. They are not dropped
in a way that makes neighbouring hours look consecutive.
"""

from __future__ import annotations

import calendar
from collections.abc import Iterable
from datetime import date, datetime, timedelta

import pandas as pd

from dk1_power.data.timestamps import expected_utc_interval_starts, wall_time_in_copenhagen
from dk1_power.research.definitions import DESCRIPTIVE_ROLES, expected_hour_count


def descriptive_mask(frame: pd.DataFrame) -> pd.Series:
    """Rows from local 2020 onward. Boundary hours before that stay out."""

    if frame.empty:
        return pd.Series(dtype=bool)
    return frame["sample_role"].isin(DESCRIPTIVE_ROLES)


def common_ytd_cutoff(local_dates: Iterable[date]) -> date | None:
    """Latest Danish local date among dates that have already been accepted.

    This is not the research cutoff. A comparable year-to-date window uses
    ``latest_complete_local_day``, which drops a final day that is only partly
    observed.
    """

    dates = list(local_dates)
    if not dates:
        return None
    return max(dates)


def latest_complete_local_day(observed_utc: Iterable[datetime]) -> date | None:
    """Latest Danish local day whose expected UTC hours are all present.

    Expected hours come from the Danish civil clock, so a spring day has 23
    hours and an autumn day has 25. A day that contains only some of those
    delivery intervals is not used as the common cutoff.
    """

    by_day: dict[date, set[int]] = {}
    for value in observed_utc:
        if value is None or pd.isna(value):
            continue
        local_day, key = _utc_delivery_key(value)
        by_day.setdefault(local_day, set()).add(key)
    for day in sorted(by_day, reverse=True):
        starts = expected_utc_interval_starts(day, timedelta(hours=1))
        expected = {_utc_delivery_key(instant)[1] for instant in starts}
        if expected and expected <= by_day[day]:
            return day
    return None


def _utc_delivery_key(value: datetime) -> tuple[date, int]:
    """Local calendar day and UTC nanoseconds of one delivery timestamp."""

    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        raise ValueError("delivery timestamps must be timezone-aware UTC")
    stamp = stamp.tz_convert("UTC").replace(microsecond=0)
    local_day = wall_time_in_copenhagen(stamp.to_pydatetime()).date()
    return local_day, int(stamp.value)


def ytd_end_exclusive(year: int, cutoff: date) -> date:
    """Exclusive end of the common year-to-date window inside ``year``.

    A 29 February cutoff includes 29 February only in a leap year. A non-leap
    year then ends at the start of 1 March, which is the day after 28 February.
    """

    if cutoff.month == 2 and cutoff.day == 29 and not calendar.isleap(year):
        return date(year, 3, 1)
    return date(year, cutoff.month, cutoff.day) + timedelta(days=1)


def in_common_ytd(local_day: date, cutoff: date) -> bool:
    """True when the month and day fall on or before the common cutoff."""

    if cutoff.month == 2 and cutoff.day == 29 and not calendar.isleap(local_day.year):
        return (local_day.month, local_day.day) <= (2, 28)
    return (local_day.month, local_day.day) <= (cutoff.month, cutoff.day)


def fill_year_span(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Insert local years that have no rows so a gap stays visible.

    An empty year is a partial year with zero observed hours. Its energy is
    not shown as zero generation. The coverage row is the absence.
    """

    if not rows:
        return []
    by_year = {int(row["local_year"]): row for row in rows}
    start = min(by_year)
    end = max(by_year)
    filled: list[dict[str, object]] = []
    for year in range(start, end + 1):
        if year in by_year:
            filled.append(by_year[year])
            continue
        absent = year_coverage(year, 0)
        absent["sample_role"] = "development" if year < 2025 else "validation" if year < 2026 else "examined"
        filled.append(absent)
    return filled


def year_coverage(local_year: int, observed_hours: int) -> dict[str, object]:
    """Observed hours against the Danish local calendar year. No annualisation."""

    expected = expected_hour_count(date(local_year, 1, 1), date(local_year + 1, 1, 1))
    complete = observed_hours == expected
    return {
        "local_year": local_year,
        "observed_hours": observed_hours,
        "expected_hours": expected,
        "missing_hours": expected - observed_hours,
        "coverage": observed_hours / expected if expected else None,
        "calendar_label": "complete_calendar_year" if complete else "partial_year",
        "annualised": False,
    }


def missing_delivery_hours(
    observed: Iterable[datetime],
    windows: Iterable[tuple[date, date]],
) -> pd.DataFrame:
    """Required UTC hours inside requested windows that are absent.

    ``interior_gap`` means an observed hour exists both before and after the
    missing timestamp. ``leading_absence`` and ``trailing_absence`` sit outside
    the observed span. None of these labels is a publication-delay finding.
    """

    observed_set = {instant for instant in observed}
    ordered = sorted(observed_set)
    first = ordered[0] if ordered else None
    last = ordered[-1] if ordered else None
    rows: list[dict[str, object]] = []
    seen: set[datetime] = set()
    for start, end in windows:
        if end <= start:
            continue
        day = start
        while day < end:
            for instant in expected_utc_interval_starts(day, timedelta(hours=1)):
                if instant in observed_set or instant in seen:
                    continue
                seen.add(instant)
                local = wall_time_in_copenhagen(instant)
                if first is None or last is None:
                    location = "unobserved_window"
                elif instant < first:
                    location = "leading_absence"
                elif instant > last:
                    location = "trailing_absence"
                else:
                    location = "interior_gap"
                rows.append(
                    {
                        "hour_utc": instant.isoformat(),
                        "local_timestamp": local.isoformat(),
                        "local_date": local.date().isoformat(),
                        "location": location,
                        "interpretation": "unclassified_absence",
                    }
                )
            day += timedelta(days=1)
    return pd.DataFrame(rows)


def figure_caption(
    *,
    title: str,
    quantity: str,
    start: str,
    end: str,
    observations: int,
    unit: str,
    source: str,
    note: str = "",
) -> str:
    """Caption from the hours actually used.

    ``observations`` is that hour count. It is not the number of rows in an
    aggregated table, and it is not the size of a wider warehouse sample.
    """

    parts = [
        f"{title}.",
        f"{quantity} ({unit}).",
        f"Danish local {start} through {end}.",
        f"n={observations}.",
    ]
    if note:
        parts.append(note.rstrip(".") + ".")
    parts.append(f"Source: {source}.")
    return " ".join(parts)
