"""Expected delivery keys, DST days, and publication boundaries."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from dk1_power.data.coverage import (
    ELSPOT_FIRST_HOUR_UTC,
    assess_window,
    classify_delivery,
)
from dk1_power.data.schemas import spec_for
from dk1_power.data.timestamps import COPENHAGEN, ELSPOT_FINAL_HOUR_UTC, expected_utc_interval_starts

ELSPOT = spec_for("Elspotprices")
SETTLEMENT = spec_for("ProductionConsumptionSettlement")
DAY_AHEAD = spec_for("DayAheadPrices")
AS_OF = datetime(2026, 12, 7, 12, tzinfo=COPENHAGEN)


def _hours(day: date) -> list[datetime]:
    return expected_utc_interval_starts(day, timedelta(hours=1))


def test_one_hour_does_not_cover_a_normal_day() -> None:
    day = date(2024, 6, 15)
    hours = _hours(day)
    assert len(hours) == 24
    observed = {hours[-1]}
    assessment = assess_window(ELSPOT, day, day + timedelta(days=1), observed, as_of=AS_OF)
    assert assessment.status == "partial"
    assert assessment.missing_required[0] == hours[0]
    assert assessment.missing_required[-1] == hours[-2]
    assert hours[0] in assessment.missing_required
    assert hours[-1] not in assessment.missing_required


def test_missing_edges_and_empty_window() -> None:
    day = date(2024, 6, 15)
    hours = _hours(day)
    start = day
    end = day + timedelta(days=1)
    missing_first = assess_window(ELSPOT, start, end, set(hours[1:]), as_of=AS_OF)
    assert missing_first.missing_required == (hours[0],)
    missing_last = assess_window(ELSPOT, start, end, set(hours[:-1]), as_of=AS_OF)
    assert missing_last.missing_required == (hours[-1],)
    empty = assess_window(ELSPOT, start, end, set(), as_of=AS_OF)
    assert empty.status == "partial"
    assert empty.required_count == 24
    endpoints = assess_window(ELSPOT, start, end, {hours[0], hours[-1]}, as_of=AS_OF)
    assert len(endpoints.missing_required) == 22


def test_complete_dst_days_validate() -> None:
    spring = date(2024, 3, 31)
    autumn = date(2024, 10, 27)
    spring_hours = _hours(spring)
    autumn_hours = _hours(autumn)
    assert len(spring_hours) == 23
    assert len(autumn_hours) == 25
    spring_result = assess_window(ELSPOT, spring, spring + timedelta(days=1), set(spring_hours), as_of=AS_OF)
    autumn_result = assess_window(ELSPOT, autumn, autumn + timedelta(days=1), set(autumn_hours), as_of=AS_OF)
    assert spring_result.status == "validated"
    assert autumn_result.status == "validated"
    short_spring = assess_window(ELSPOT, spring, spring + timedelta(days=1), set(spring_hours[:-1]), as_of=AS_OF)
    assert short_spring.status == "partial"


def test_discontinued_and_pre_start_boundaries() -> None:
    after = assess_window(
        ELSPOT,
        date(2025, 10, 1),
        date(2025, 10, 2),
        set(),
        as_of=AS_OF,
    )
    assert after.status == "expected_unavailable"
    assert after.required_count == 0
    before = assess_window(ELSPOT, date(1999, 6, 1), date(1999, 6, 2), set(), as_of=AS_OF)
    assert before.status == "expected_unavailable"
    last_day = date(2025, 9, 30)
    last_hours = _hours(last_day)
    assert last_hours[-1] == ELSPOT_FINAL_HOUR_UTC
    assert last_hours[0] == datetime(2025, 9, 29, 22, tzinfo=UTC)
    spanning = assess_window(
        ELSPOT,
        last_day,
        date(2025, 10, 2),
        set(last_hours),
        as_of=AS_OF,
    )
    assert spanning.status == "validated"
    assert classify_delivery("Elspotprices", ELSPOT_FIRST_HOUR_UTC, AS_OF) == "required"
    assert classify_delivery("Elspotprices", ELSPOT_FINAL_HOUR_UTC + timedelta(hours=1), AS_OF) == "outside_lifetime"


def test_settlement_publication_delay_is_not_an_unexpected_gap() -> None:
    recent = date(2026, 12, 1)
    recent_result = assess_window(SETTLEMENT, recent, recent + timedelta(days=1), set(), as_of=AS_OF)
    assert recent_result.status == "expected_unavailable"
    assert recent_result.missing_unpublished
    assert recent_result.missing_required == ()
    old = date(2026, 10, 1)
    old_result = assess_window(SETTLEMENT, old, old + timedelta(days=1), set(), as_of=AS_OF)
    assert old_result.status == "partial"
    assert old_result.required_count == 24
    assert classify_delivery("ProductionConsumptionSettlement", datetime(2026, 11, 21, 12, tzinfo=UTC), AS_OF) == (
        "required"
    )
    assert (
        classify_delivery("ProductionConsumptionSettlement", datetime(2026, 11, 22, 12, tzinfo=UTC), AS_OF)
        == "publication_delay"
    )


def test_future_day_ahead_is_unpublished_before_the_pickup_time() -> None:
    early = datetime(2026, 12, 7, 10, tzinfo=COPENHAGEN)
    late = datetime(2026, 12, 7, 15, tzinfo=COPENHAGEN)
    nxt = date(2026, 12, 8)
    early_result = assess_window(DAY_AHEAD, nxt, nxt + timedelta(days=1), set(), as_of=early)
    late_result = assess_window(DAY_AHEAD, nxt, nxt + timedelta(days=1), set(), as_of=late)
    assert early_result.status == "expected_unavailable"
    assert late_result.status == "partial"
    assert late_result.required_count == 96
