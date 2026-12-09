"""Batch shapes for the neighbouring-price history.

Hourly history uses Energinet Elspotprices through the Danish local day
before 1 October 2025. Quarter-hour history uses DayAheadPrices from that
local day onward. NL is not a price area in either dataset. DK1 is already
stored in the DK1 warehouse and is not requested again.

A two-calendar-month hourly window for the five zones stays under 7,500
rows. A fourteen-day quarter-hour window stays under 7,000 rows, including
one autumn 25-hour day. Both fit in one page at the 10,000-row limit that
the DK1 historical checks accepted. Pagination remains in place when a
response comes back full.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta

from dk1_power.data.schemas import DAY_AHEAD, ELSPOT
from dk1_power.data.timestamps import expected_utc_interval_starts

NEIGHBOUR_ZONES: tuple[str, ...] = ("DK2", "DE", "NO2", "SE3", "SE4")
EXCLUDED_ZONES: tuple[str, ...] = ("DK1", "NL")
PAGE_LIMIT = 10_000
PERIOD_START = date(2020, 1, 1)
PERIOD_END = date(2026, 12, 8)
ELSPOT_LOCAL_END = date(2025, 10, 1)
DAYAHEAD_LOCAL_START = date(2025, 10, 1)
HOURLY_MONTHS = 2
QUARTER_DAYS = 14


@dataclass(frozen=True)
class PriceBatch:
    """One dataset request, half-open on Danish local dates."""

    dataset: str
    local_start: date
    local_end: date
    resolution: str
    zones: tuple[str, ...] = NEIGHBOUR_ZONES

    def __post_init__(self) -> None:
        if self.local_start >= self.local_end:
            raise ValueError("batch end must be after batch start")
        if not self.zones:
            raise ValueError("a batch needs at least one bidding zone")
        overlap = set(self.zones) & set(EXCLUDED_ZONES)
        if overlap:
            raise ValueError(f"batch zones include excluded areas: {sorted(overlap)}")

    @property
    def step(self) -> timedelta:
        if self.resolution == "PT1H":
            return timedelta(hours=1)
        if self.resolution == "PT15M":
            return timedelta(minutes=15)
        raise ValueError(f"unsupported resolution {self.resolution}")

    @property
    def spec_sort(self) -> str:
        if self.dataset == ELSPOT.name:
            return ELSPOT.sort
        if self.dataset == DAY_AHEAD.name:
            return DAY_AHEAD.sort
        raise ValueError(f"unsupported dataset {self.dataset}")

    @property
    def key_fields(self) -> tuple[str, ...]:
        if self.dataset == ELSPOT.name:
            return ELSPOT.key_fields
        if self.dataset == DAY_AHEAD.name:
            return DAY_AHEAD.key_fields
        raise ValueError(f"unsupported dataset {self.dataset}")

    def filter_json(self) -> str:
        return json.dumps({"PriceArea": list(self.zones)}, separators=(",", ":"))

    def maximum_rows(self) -> int:
        """Upper bound on native rows, counting real Danish day lengths."""

        total = 0
        day = self.local_start
        while day < self.local_end:
            total += len(expected_utc_interval_starts(day, self.step))
            day += timedelta(days=1)
        return total * len(self.zones)


def hourly_batches(
    start: date = PERIOD_START,
    end: date = ELSPOT_LOCAL_END,
) -> list[PriceBatch]:
    """Two-calendar-month Elspot windows, clipped to the hourly regime."""

    if start < PERIOD_START or end > ELSPOT_LOCAL_END:
        raise ValueError("hourly batches stay inside 2020-01-01 and 2025-10-01")
    batches: list[PriceBatch] = []
    cursor = start
    while cursor < end:
        nxt = min(_add_months(cursor, HOURLY_MONTHS), end)
        batches.append(PriceBatch(ELSPOT.name, cursor, nxt, ELSPOT.resolution))
        cursor = nxt
    return batches


def quarter_batches(
    start: date = DAYAHEAD_LOCAL_START,
    end: date = PERIOD_END,
) -> list[PriceBatch]:
    """Fourteen-day DayAhead windows, clipped to the quarter-hour regime."""

    if start < DAYAHEAD_LOCAL_START or end > PERIOD_END:
        raise ValueError("quarter batches stay inside 2025-10-01 and 2026-12-08")
    batches: list[PriceBatch] = []
    cursor = start
    while cursor < end:
        nxt = min(cursor + timedelta(days=QUARTER_DAYS), end)
        batches.append(PriceBatch(DAY_AHEAD.name, cursor, nxt, DAY_AHEAD.resolution))
        cursor = nxt
    return batches


def planned_batches() -> list[PriceBatch]:
    """Full neighbouring history. This plans requests; it does not send them."""

    return [*hourly_batches(), *quarter_batches()]


def _add_months(day: date, months: int) -> date:
    if day.day != 1:
        raise ValueError("hourly batches start on the first of a month")
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, 1)
