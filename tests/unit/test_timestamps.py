"""UTC keys, Danish local windows, and DST interval counts."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from dk1_power.data.timestamps import (
    DAYAHEAD_FIRST_QUARTER_UTC,
    ELSPOT_FINAL_HOUR_UTC,
    QUARTER,
    danish_calendar_window,
    expected_utc_interval_starts,
    in_half_open,
    local_window_to_utc,
    parse_source_utc,
    timestamps_consistent,
    wall_time_in_copenhagen,
)


def test_naive_utc_string_is_aware() -> None:
    parsed = parse_source_utc("2025-09-30T21:00:00")
    assert parsed == ELSPOT_FINAL_HOUR_UTC
    assert parsed.tzinfo is UTC


def test_danish_calendar_window_and_exact_utc_filter() -> None:
    assert danish_calendar_window(date(2025, 9, 29), date(2025, 10, 1)) == (
        "2025-09-29T00:00",
        "2025-10-01T00:00",
    )
    start, end = local_window_to_utc(date(2025, 9, 30), date(2025, 10, 1))
    assert start == datetime(2025, 9, 29, 22, tzinfo=UTC)
    assert end == datetime(2025, 9, 30, 22, tzinfo=UTC)
    assert in_half_open(ELSPOT_FINAL_HOUR_UTC, start, end)
    assert not in_half_open(DAYAHEAD_FIRST_QUARTER_UTC, start, end)
    assert not in_half_open(end, start, end)


def test_dst_interval_counts() -> None:
    assert len(expected_utc_interval_starts(date(2026, 1, 15), timedelta(hours=1))) == 24
    assert len(expected_utc_interval_starts(date(2026, 3, 29), timedelta(hours=1))) == 23
    assert len(expected_utc_interval_starts(date(2026, 10, 25), timedelta(hours=1))) == 25
    assert len(expected_utc_interval_starts(date(2026, 1, 15), QUARTER)) == 96
    assert len(expected_utc_interval_starts(date(2026, 3, 29), QUARTER)) == 92
    assert len(expected_utc_interval_starts(date(2026, 10, 25), QUARTER)) == 100


def test_repeated_local_hour_stays_distinct() -> None:
    hours = expected_utc_interval_starts(date(2024, 10, 27), timedelta(hours=1))
    walls = [wall_time_in_copenhagen(hour) for hour in hours]
    repeated = [wall for wall in walls if wall.hour == 2 and wall.minute == 0]
    assert len(hours) == 25
    assert len(repeated) == 2
    assert len(set(hours)) == 25
    assert repeated[0] == repeated[1]
    local = repeated[0].strftime("%Y-%m-%dT%H:%M:%S")
    matching = [hour for hour in hours if timestamps_consistent(hour.strftime("%Y-%m-%dT%H:%M:%S"), local)]
    assert len(matching) == 2


def test_inconsistent_local_timestamp() -> None:
    assert timestamps_consistent("2024-06-15T10:00:00", "2024-06-15T12:00:00")
    assert not timestamps_consistent("2024-06-15T10:00:00", "2024-06-15T10:00:00")


def test_spring_gap_has_no_local_0200() -> None:
    hours = expected_utc_interval_starts(date(2026, 3, 29), timedelta(hours=1))
    walls = [wall_time_in_copenhagen(hour) for hour in hours]
    assert all(not (wall.hour == 2) for wall in walls)
    assert len(hours) == 23
