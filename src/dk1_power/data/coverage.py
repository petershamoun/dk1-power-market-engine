"""Expected delivery intervals for a requested Danish-local window.

Successful HTTP retrieval and completed pagination are not the same thing as
validated temporal coverage. A window is validated only when every required
UTC interval start is present. Intervals before a dataset began, after it was
discontinued, inside the settlement publication delay, or in a delivery period
that is not yet published are not required.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from dk1_power.data.schemas import DatasetSpec
from dk1_power.data.timestamps import (
    COPENHAGEN,
    DAYAHEAD_FIRST_QUARTER_UTC,
    ELSPOT_FINAL_HOUR_UTC,
    expected_utc_interval_starts,
    wall_time_in_copenhagen,
)

# Verified DK1 lifetimes. Local dataFrom values are Danish local midnights.
# Elspot's first hour is 1999-07-01 00:00 CEST. Settlement's first hour is
# 2005-01-01 00:00 CET. Forecasts_Hour begins at local 2019-10-31.
ELSPOT_FIRST_HOUR_UTC = datetime(1999, 6, 30, 22, tzinfo=UTC)
SETTLEMENT_FIRST_HOUR_UTC = datetime(2004, 12, 31, 23, tzinfo=UTC)
FORECAST_FIRST_HOUR_UTC = datetime(2019, 10, 30, 23, tzinfo=UTC)

# Upper end of the audited 9–15 day settlement publication delay.
SETTLEMENT_PUBLICATION_DELAY_DAYS = 15

# The DayAheadPrices comment says a call between 13:00 and 14:00 CET is enough
# to pick up the next delivery day. Before 14:00 Europe/Copenhagen that next
# day is treated as not yet published.
DAYAHEAD_NEXT_DAY_READY = time(14, 0)

Requirement = Literal["required", "outside_lifetime", "publication_delay", "future_unpublished"]


@dataclass(frozen=True)
class CoverageAssessment:
    """Coverage of one requested window against one set of observed instants."""

    status: str
    required_count: int
    missing_required: tuple[datetime, ...]
    missing_unpublished: tuple[tuple[datetime, str], ...]

    @property
    def validated(self) -> bool:
        return self.status == "validated"


def classify_delivery(dataset: str, instant: datetime, as_of: datetime) -> Requirement:
    """Classify one UTC interval start against lifetime and publication timing."""

    moment = _aware(as_of)
    local_now = moment.astimezone(COPENHAGEN)
    local_day = wall_time_in_copenhagen(instant).date()
    if dataset == "Elspotprices":
        if instant < ELSPOT_FIRST_HOUR_UTC or instant > ELSPOT_FINAL_HOUR_UTC:
            return "outside_lifetime"
        return "required"
    if dataset == "DayAheadPrices":
        if instant < DAYAHEAD_FIRST_QUARTER_UTC:
            return "outside_lifetime"
        return _ahead_publication(local_day, local_now)
    if dataset == "ProductionConsumptionSettlement":
        if instant < SETTLEMENT_FIRST_HOUR_UTC:
            return "outside_lifetime"
        if local_day > local_now.date():
            return "future_unpublished"
        if local_day >= local_now.date() - timedelta(days=SETTLEMENT_PUBLICATION_DELAY_DAYS):
            return "publication_delay"
        return "required"
    if dataset == "Forecasts_Hour":
        if instant < FORECAST_FIRST_HOUR_UTC:
            return "outside_lifetime"
        if local_day > local_now.date() + timedelta(days=1):
            return "future_unpublished"
        return "required"
    raise ValueError(f"unknown dataset {dataset}")


def assess_window(
    spec: DatasetSpec,
    start: date,
    end: date,
    observed: set[datetime],
    *,
    as_of: datetime,
) -> CoverageAssessment:
    """Compare observed UTC interval starts with the intervals the window requires.

    The comparison is the set of interval starts, including the first and last
    hour of each requested local day. The minimum and maximum observed
    timestamps are not used as a substitute for that set.
    """

    required: set[datetime] = set()
    unpublished: dict[datetime, str] = {}
    step = timedelta(minutes=spec.step_minutes)
    day = start
    while day < end:
        for instant in expected_utc_interval_starts(day, step):
            kind = classify_delivery(spec.name, instant, as_of)
            if kind == "required":
                required.add(instant)
            elif kind in {"publication_delay", "future_unpublished"}:
                unpublished[instant] = kind
        day += timedelta(days=1)
    missing_required = tuple(sorted(required - observed))
    missing_unpublished = tuple(
        sorted((instant, unpublished[instant]) for instant in unpublished if instant not in observed)
    )
    if missing_required:
        status = "partial"
    elif required:
        status = "validated"
    else:
        status = "expected_unavailable"
    return CoverageAssessment(
        status=status,
        required_count=len(required),
        missing_required=missing_required,
        missing_unpublished=missing_unpublished,
    )


def _ahead_publication(local_day: date, local_now: datetime) -> Requirement:
    next_day = local_now.date() + timedelta(days=1)
    if local_day > next_day:
        return "future_unpublished"
    if local_day == next_day and local_now.time() < DAYAHEAD_NEXT_DAY_READY:
        return "future_unpublished"
    return "required"


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment
