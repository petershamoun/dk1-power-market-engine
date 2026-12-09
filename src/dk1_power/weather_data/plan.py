"""Acquisition plans. Building a plan does not open the archive."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from dk1_power.forecasting.origin import delivery_horizon
from dk1_power.weather_data.availability import (
    KnownDelay,
    cycle_rejected,
    evidence_for,
    fallback_initialisation,
    is_known_incomplete,
    origin_for,
    primary_initialisation,
    reconstructed_eligible_at,
)
from dk1_power.weather_data.errors import PlanError
from dk1_power.weather_data.spec import (
    ESTIMATED_BYTES_PER_RUN,
    FALLBACK_LEAD_HOURS,
    HISTORICAL_END,
    HISTORICAL_START,
    PRIMARY_LEAD_HOURS,
)


@dataclass(frozen=True)
class PlannedRun:
    """One initialisation chosen for one delivery date, or an explicit gap."""

    delivery_local_date: date
    origin_at_utc: object
    init_time_utc: object | None
    role: str
    lead_hours: tuple[int, ...]
    earliest_eligible_at_utc: object | None
    availability_evidence: str
    source_incomplete: bool
    status: str
    rejection: str
    estimated_bytes: int
    local_hour_count: int


def delivery_dates(start: date, end: date) -> tuple[date, ...]:
    """Inclusive delivery dates. Both ends are local civil dates."""

    if end < start:
        raise PlanError("end date is before the start date")
    if start < HISTORICAL_START or end > HISTORICAL_END:
        raise PlanError(
            f"delivery dates must stay inside {HISTORICAL_START.isoformat()} through {HISTORICAL_END.isoformat()}"
        )
    days: list[date] = []
    cursor = start
    while cursor <= end:
        days.append(cursor)
        cursor += timedelta(days=1)
    return tuple(days)


def plan_delivery_day(day: date, delays: tuple[KnownDelay, ...] = ()) -> PlannedRun:
    """Choose 00:00 UTC on D-1, or 12:00 UTC on D-2 when that cycle is rejected."""

    horizon = delivery_horizon(day)
    origin = origin_for(day)
    candidates = (
        ("primary_00utc_d_minus_1", primary_initialisation(day), PRIMARY_LEAD_HOURS),
        ("fallback_12utc_d_minus_2", fallback_initialisation(day), FALLBACK_LEAD_HOURS),
    )
    rejections: list[str] = []
    for role, init, leads in candidates:
        reason = cycle_rejected(init, origin, delays)
        if reason is not None:
            rejections.append(f"{role}:{reason}")
            continue
        return PlannedRun(
            delivery_local_date=day,
            origin_at_utc=origin,
            init_time_utc=init,
            role=role,
            lead_hours=leads,
            earliest_eligible_at_utc=reconstructed_eligible_at(init),
            availability_evidence=evidence_for(init),
            source_incomplete=is_known_incomplete(init),
            status="planned",
            rejection="",
            estimated_bytes=ESTIMATED_BYTES_PER_RUN,
            local_hour_count=horizon.hour_count,
        )
    return PlannedRun(
        delivery_local_date=day,
        origin_at_utc=origin,
        init_time_utc=None,
        role="none",
        lead_hours=(),
        earliest_eligible_at_utc=None,
        availability_evidence="",
        source_incomplete=False,
        status="no_eligible_run",
        rejection=";".join(rejections),
        estimated_bytes=0,
        local_hour_count=horizon.hour_count,
    )


def plan_window(start: date, end: date, delays: tuple[KnownDelay, ...] = ()) -> tuple[PlannedRun, ...]:
    return tuple(plan_delivery_day(day, delays) for day in delivery_dates(start, end))


def fallback_covers_delivery_day(day: date) -> int:
    """Largest lead required so the 12:00 UTC D-2 cube covers every hourly radiation interval."""

    init = fallback_initialisation(day)
    horizon = delivery_horizon(day)
    last_end = horizon.hourly[-1].delivery_time_utc
    # The hourly mean for the last settlement hour ends one hour after it starts.
    end = last_end + timedelta(hours=1)
    lead = int((end - init).total_seconds() // 3600)
    if lead not in FALLBACK_LEAD_HOURS:
        raise PlanError(f"fallback lead {lead} for {day.isoformat()} is outside the extracted range")
    return lead
