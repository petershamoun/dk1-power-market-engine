"""Hourly EUR harmonisation. Fixtures are synthetic."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

from dk1_power.data.timestamps import (
    DAYAHEAD_FIRST_QUARTER_UTC,
    ELSPOT_FINAL_HOUR_UTC,
    QUARTER,
    expected_utc_interval_starts,
)
from dk1_power.data.transforms import build_price_hours
from tests.fixtures.synthetic import elspot_record, quarter_record

BUILT = datetime(2026, 12, 7, 16, tzinfo=UTC)


def _rows_from_records(kind: str, records: list[dict[str, object]]) -> list[dict[str, object]]:
    rows = []
    for record in records:
        if kind == "elspot":
            rows.append(
                {
                    "hour_utc": datetime.fromisoformat(str(record["HourUTC"])).replace(tzinfo=UTC),
                    "price_area": record["PriceArea"],
                    "spot_price_eur": record["SpotPriceEUR"],
                }
            )
        else:
            rows.append(
                {
                    "time_utc": datetime.fromisoformat(str(record["TimeUTC"])).replace(tzinfo=UTC),
                    "price_area": record["PriceArea"],
                    "day_ahead_price_eur": record["DayAheadPriceEUR"],
                }
            )
    return rows


def test_historical_hourly_price_and_transition() -> None:
    final = elspot_record(ELSPOT_FINAL_HOUR_UTC, 92.540001)
    stray = elspot_record(DAYAHEAD_FIRST_QUARTER_UTC, 1.0)
    quarters = [
        quarter_record(DAYAHEAD_FIRST_QUARTER_UTC, 102.599998),
        quarter_record(DAYAHEAD_FIRST_QUARTER_UTC + timedelta(minutes=15), 92.239998),
        quarter_record(DAYAHEAD_FIRST_QUARTER_UTC + timedelta(minutes=30), 86.029999),
        quarter_record(DAYAHEAD_FIRST_QUARTER_UTC + timedelta(minutes=45), 85.389999),
        quarter_record(ELSPOT_FINAL_HOUR_UTC, 50.0),
    ]
    hours = build_price_hours(
        _rows_from_records("elspot", [final, stray]),
        _rows_from_records("dayahead", quarters),
        built_at=BUILT,
    )
    by_hour = {row["hour_utc"]: row for row in hours}
    assert set(by_hour) == {ELSPOT_FINAL_HOUR_UTC, DAYAHEAD_FIRST_QUARTER_UTC}
    elspot_hour = by_hour[ELSPOT_FINAL_HOUR_UTC]
    assert elspot_hour["price_eur"] == 92.540001
    assert elspot_hour["source_dataset"] == "Elspotprices"
    assert elspot_hour["original_resolution"] == "PT1H"
    assert elspot_hour["quarter_count"] is None
    assert elspot_hour["completeness"] == "complete"
    assert elspot_hour["delivery_time_utc"] == ELSPOT_FINAL_HOUR_UTC
    derived = by_hour[DAYAHEAD_FIRST_QUARTER_UTC]
    assert derived["source_dataset"] == "DayAheadPrices"
    assert derived["original_resolution"] == "PT15M"
    assert derived["quarter_count"] == 4
    assert derived["completeness"] == "complete"
    assert math.isclose(derived["price_eur"], 91.5649985, abs_tol=1e-9)
    assert derived["price_eur"] not in {102.599998, 92.239998, 86.029999, 85.389999}


def test_negative_and_zero_prices_are_retained() -> None:
    hour = datetime(2024, 6, 15, 10, tzinfo=UTC)
    negative = build_price_hours(
        _rows_from_records("elspot", [elspot_record(hour, -440.1), elspot_record(hour + timedelta(hours=1), 0.0)]),
        [],
        built_at=BUILT,
    )
    assert [row["price_eur"] for row in negative] == [-440.1, 0.0]
    assert all(row["completeness"] == "complete" for row in negative)
    quarters = [quarter_record(DAYAHEAD_FIRST_QUARTER_UTC + timedelta(minutes=15 * index), 0.0) for index in range(4)]
    zero = build_price_hours([], _rows_from_records("dayahead", quarters), built_at=BUILT)
    assert zero[0]["price_eur"] == 0.0
    assert zero[0]["completeness"] == "complete"


def test_missing_duplicate_and_misaligned_quarters_are_not_interpolated() -> None:
    base = DAYAHEAD_FIRST_QUARTER_UTC
    missing = [
        quarter_record(base, 10.0),
        quarter_record(base + timedelta(minutes=15), 20.0),
        quarter_record(base + timedelta(minutes=30), 30.0),
    ]
    duplicate = missing + [
        quarter_record(base + timedelta(minutes=45), 40.0),
        quarter_record(base, 99.0),
    ]
    misaligned = [
        quarter_record(base, 10.0),
        quarter_record(base + timedelta(minutes=10), 20.0),
        quarter_record(base + timedelta(minutes=30), 30.0),
        quarter_record(base + timedelta(minutes=45), 40.0),
    ]
    next_hour = [quarter_record(base + timedelta(hours=1, minutes=15 * index), 5.0) for index in range(4)]
    rows = build_price_hours(
        [],
        _rows_from_records("dayahead", missing + next_hour),
        built_at=BUILT,
    )
    by_hour = {row["hour_utc"]: row for row in rows}
    assert by_hour[base]["price_eur"] is None
    assert by_hour[base]["completeness"] == "incomplete"
    assert "missing_quarters" in by_hour[base]["quality_flag"]
    assert by_hour[base + timedelta(hours=1)]["price_eur"] == 5.0

    duplicated = build_price_hours([], _rows_from_records("dayahead", duplicate), built_at=BUILT)[0]
    assert duplicated["price_eur"] is None
    assert "duplicate_quarters" in duplicated["quality_flag"]

    invalid = build_price_hours([], _rows_from_records("dayahead", misaligned), built_at=BUILT)[0]
    assert invalid["price_eur"] is None
    assert "invalid_quarter_alignment" in invalid["quality_flag"]


def test_dst_quarter_aggregation() -> None:
    for local_day, expected_hours in ((date(2026, 3, 29), 23), (date(2026, 10, 25), 25)):
        quarters = expected_utc_interval_starts(local_day, QUARTER)
        records = [quarter_record(instant, 4.0) for instant in quarters]
        # Shift the series onto the day-ahead side of the transition by using dates after it.
        rows = build_price_hours([], _rows_from_records("dayahead", records), built_at=BUILT)
        assert len(rows) == expected_hours
        assert all(row["completeness"] == "complete" and row["quarter_count"] == 4 for row in rows)
        assert all(row["price_eur"] == 4.0 for row in rows)
