"""Hourly EUR/MWh series from native neighbour prices.

Quarter-hours become an hourly price only as the arithmetic mean of the
four UTC quarters at minutes 00, 15, 30 and 45. A missing, null, duplicate
or misaligned quarter leaves that hour null. Nothing is interpolated, and
a missing hour is stored as a null rather than copied from a neighbour.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from dk1_power.data.timestamps import expected_utc_interval_starts
from dk1_power.data.transforms import build_price_hours
from market_data.records import NativePrice


def build_neighbour_hours(
    native: list[NativePrice],
    *,
    dataset: str,
    local_start: date,
    local_end: date,
    zones: tuple[str, ...],
    built_at: datetime,
) -> list[dict[str, object]]:
    """One row per expected Danish hour and zone inside the local window."""

    elspot: list[dict[str, object]] = []
    dayahead: list[dict[str, object]] = []
    for row in native:
        if row.source_dataset == "Elspotprices":
            elspot.append(
                {
                    "hour_utc": row.delivery_time_utc,
                    "price_area": row.price_area,
                    "spot_price_eur": row.price_eur,
                }
            )
        elif row.source_dataset == "DayAheadPrices":
            dayahead.append(
                {
                    "time_utc": row.delivery_time_utc,
                    "price_area": row.price_area,
                    "day_ahead_price_eur": row.price_eur,
                }
            )
        else:
            raise ValueError(f"unsupported dataset {row.source_dataset}")
    produced = build_price_hours(elspot, dayahead, built_at=built_at)
    by_key = {(row["hour_utc"], str(row["price_area"])): row for row in produced}
    rows: list[dict[str, object]] = []
    day = local_start
    while day < local_end:
        for instant in expected_utc_interval_starts(day, timedelta(hours=1)):
            for zone in zones:
                found = by_key.get((instant, zone))
                if found is None:
                    source = dataset
                    resolution = "PT15M" if dataset == "DayAheadPrices" else "PT1H"
                    rows.append(
                        {
                            "hour_utc": instant,
                            "delivery_time_utc": instant,
                            "price_area": zone,
                            "price_eur": None,
                            "source_dataset": source,
                            "original_resolution": resolution,
                            "quarter_count": 0 if resolution == "PT15M" else None,
                            "completeness": "missing",
                            "quality_flag": "missing_observation",
                            "built_at": built_at,
                        }
                    )
                else:
                    rows.append(found)
        day += timedelta(days=1)
    return rows
