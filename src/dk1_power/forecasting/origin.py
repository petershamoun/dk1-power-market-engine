"""Forecast origins and Danish delivery horizons.

The provisional research origin is 11:00 Europe/Copenhagen on the civil day
before delivery. Ordinary day-ahead gate closure is noon Europe/Copenhagen
on that same day, including daylight saving. Both instants are stored in UTC.

Delivery timestamps stay on the UTC clock. A spring delivery day has 23 hours
and 92 quarters. An autumn delivery day has 25 hours and 100 quarters. The
repeated local hour remains two UTC instants.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from dk1_power.data.timestamps import COPENHAGEN, HOUR, QUARTER, expected_utc_interval_starts, wall_time_in_copenhagen

ORIGIN_RULE_ID = "11:00_europe_copenhagen_d_minus_1"
GATE_RULE_ID = "12:00_europe_copenhagen_d_minus_1"
ORIGIN_LOCAL_TIME = time(11, 0)
GATE_LOCAL_TIME = time(12, 0)


@dataclass(frozen=True)
class TimedDelivery:
    """One delivery interval and the exact elapsed time since the origin."""

    delivery_time_utc: datetime
    horizon_hours: float
    local_date: date
    local_hour: int
    local_minute: int
    local_hour_occurrence: int


@dataclass(frozen=True)
class DeliveryHorizon:
    """The full day-ahead delivery set for one Danish local date."""

    delivery_local_date: date
    origin_at_utc: datetime
    gate_closure_at_utc: datetime
    origin_rule_id: str
    gate_rule_id: str
    hourly: tuple[TimedDelivery, ...]
    quarter_hourly: tuple[TimedDelivery, ...]

    @property
    def hour_count(self) -> int:
        return len(self.hourly)

    @property
    def quarter_count(self) -> int:
        return len(self.quarter_hourly)


def as_utc(instant: datetime) -> datetime:
    """Timezone-aware UTC, truncated to seconds.

    Market delivery clocks use this. Availability comparisons use
    ``as_utc_exact`` so a subsecond publication time is not rounded down
    onto an earlier forecast origin.
    """

    if instant.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return instant.astimezone(UTC).replace(microsecond=0)


def as_utc_exact(instant: datetime) -> datetime:
    """Timezone-aware UTC with subsecond precision left intact."""

    if instant.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return instant.astimezone(UTC)


def elapsed_hours(origin_at_utc: datetime, delivery_time_utc: datetime) -> float:
    """Exact elapsed hours from the origin to a delivery interval start."""

    return (as_utc(delivery_time_utc) - as_utc(origin_at_utc)).total_seconds() / 3600.0


def local_civil_instant(day: date, clock: time) -> datetime:
    """An Europe/Copenhagen civil time as UTC.

    11:00 and 12:00 exist on transition days because the Danish transition is
    at 02:00. The fold does not arise at those clocks.
    """

    local = datetime.combine(day, clock, tzinfo=COPENHAGEN)
    return as_utc(local)


def origin_and_gate(delivery_local_date: date) -> tuple[datetime, datetime]:
    """UTC origin and UTC gate on the civil day before ``delivery_local_date``."""

    decision_day = delivery_local_date - timedelta(days=1)
    return (
        local_civil_instant(decision_day, ORIGIN_LOCAL_TIME),
        local_civil_instant(decision_day, GATE_LOCAL_TIME),
    )


def _with_occurrence(origin_at_utc: datetime, starts: list[datetime]) -> tuple[TimedDelivery, ...]:
    seen: dict[tuple[int, int], int] = {}
    rows: list[TimedDelivery] = []
    for instant in starts:
        wall = wall_time_in_copenhagen(as_utc(instant))
        key = (wall.hour, wall.minute)
        seen[key] = seen.get(key, 0) + 1
        rows.append(
            TimedDelivery(
                delivery_time_utc=as_utc(instant),
                horizon_hours=elapsed_hours(origin_at_utc, instant),
                local_date=wall.date(),
                local_hour=wall.hour,
                local_minute=wall.minute,
                local_hour_occurrence=seen[key],
            )
        )
    return tuple(rows)


def delivery_horizon(delivery_local_date: date) -> DeliveryHorizon:
    """Hourly and quarter-hour delivery intervals for one Danish local date."""

    origin_at, gate_at = origin_and_gate(delivery_local_date)
    hourly = _with_occurrence(origin_at, expected_utc_interval_starts(delivery_local_date, HOUR))
    quarterly = _with_occurrence(origin_at, expected_utc_interval_starts(delivery_local_date, QUARTER))
    if len(hourly) not in {23, 24, 25}:
        raise ValueError(f"unexpected hourly count {len(hourly)} for {delivery_local_date.isoformat()}")
    if len(quarterly) != 4 * len(hourly):
        raise ValueError(
            f"quarter count {len(quarterly)} does not match hourly count {len(hourly)} "
            f"for {delivery_local_date.isoformat()}"
        )
    if any(row.local_date != delivery_local_date for row in hourly):
        raise ValueError("hourly delivery instants must fall on the requested local date")
    return DeliveryHorizon(
        delivery_local_date=delivery_local_date,
        origin_at_utc=origin_at,
        gate_closure_at_utc=gate_at,
        origin_rule_id=ORIGIN_RULE_ID,
        gate_rule_id=GATE_RULE_ID,
        hourly=hourly,
        quarter_hourly=quarterly,
    )
