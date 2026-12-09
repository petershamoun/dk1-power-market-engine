"""Reconstructed availability for GFS cycles.

The verified track stays empty. Archive-write time and retrieval time are
stored beside the run and are never copied into ``published_at_utc`` or
``earliest_eligible_at_utc``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from dk1_power.forecasting.asof import select_asof
from dk1_power.forecasting.contract import AvailabilityTrack, InformationRecord
from dk1_power.forecasting.origin import as_utc_exact, origin_and_gate
from dk1_power.forecasting.reasons import ReasonCode
from dk1_power.weather_data.spec import KNOWN_INCOMPLETE_INITS_UTC

# One measured 00 UTC cycle, 12 November 2024, had f024 on S3 at 03:44 UTC and
# the f048 index at 03:50 UTC. Those are object-storage times, not a
# dissemination receipt, and they are not applied as a per-day publication
# clock. 08:00 UTC is later than that observation and earlier than both the
# 09:00 UTC daylight origin and the 10:00 UTC standard-time origin.
PRIMARY_ELIGIBLE_HOUR_UTC = 8
PRIMARY_EVIDENCE = "reconstructed_gfs_00utc_leads_0_to_48_available_by_08:00_utc"
# 12 UTC cycles are treated as known at 20:00 UTC the same day. That is later
# than a typical same-day completion and still the evening before the D-1 origin.
FALLBACK_ELIGIBLE_HOUR_UTC = 20
FALLBACK_EVIDENCE = "reconstructed_gfs_12utc_d_minus_2_leads_0_to_60_available_by_20:00_utc"
PROBE_DEFINITION = "gfs_regional_availability_probe"
PROBE_UNIT = "1"


@dataclass(frozen=True)
class KnownDelay:
    """A cycle whose actual availability contradicts the reconstructed clock.

    ``available_at_utc`` is the time the cycle is treated as having become
    usable. When that instant is after the origin, the cycle is rejected.
    """

    init_time_utc: datetime
    available_at_utc: datetime
    note: str


def init_key(instant: datetime) -> str:
    return as_utc_exact(instant).isoformat()


def is_known_incomplete(init_time_utc: datetime) -> bool:
    return init_key(init_time_utc) in KNOWN_INCOMPLETE_INITS_UTC


def reconstructed_eligible_at(init_time_utc: datetime) -> datetime:
    """Conservative eligibility of a supported GFS cycle. Not a publication time."""

    init = as_utc_exact(init_time_utc)
    if init.minute or init.second or init.microsecond:
        raise ValueError("GFS initialisation must fall on an hour")
    if init.hour == 0:
        return init.replace(hour=PRIMARY_ELIGIBLE_HOUR_UTC)
    if init.hour == 12:
        return init.replace(hour=FALLBACK_ELIGIBLE_HOUR_UTC)
    raise ValueError(f"no reconstructed rule for a {init.hour:02d} UTC GFS cycle")


def evidence_for(init_time_utc: datetime) -> str:
    init = as_utc_exact(init_time_utc)
    if init.hour == 0:
        return PRIMARY_EVIDENCE
    if init.hour == 12:
        return FALLBACK_EVIDENCE
    raise ValueError(f"no evidence id for a {init.hour:02d} UTC cycle")


def delay_available_at(init_time_utc: datetime, delays: tuple[KnownDelay, ...]) -> datetime | None:
    key = init_key(init_time_utc)
    matches = [item for item in delays if init_key(item.init_time_utc) == key]
    if not matches:
        return None
    return max(as_utc_exact(item.available_at_utc) for item in matches)


def cycle_rejected(init_time_utc: datetime, origin_at_utc: datetime, delays: tuple[KnownDelay, ...]) -> str | None:
    """Return a reason when this cycle must not be used, otherwise None.

    A known incomplete cycle is still readable. Its missing hours stay
    missing. A known delay that falls after the origin rejects the cycle.
    """

    origin = as_utc_exact(origin_at_utc)
    init = as_utc_exact(init_time_utc)
    if init > origin:
        return "initialisation_after_origin"
    try:
        assumed = reconstructed_eligible_at(init)
    except ValueError:
        return "no_reconstructed_rule"
    if assumed > origin:
        return "reconstructed_clock_after_origin"
    observed = delay_available_at(init, delays)
    if observed is not None and observed > origin:
        return "known_delay_after_origin"
    return None


def primary_initialisation(delivery_local_date: date) -> datetime:
    """00:00 UTC on D-1."""

    decision = delivery_local_date - timedelta(days=1)
    return datetime(decision.year, decision.month, decision.day, 0, 0, tzinfo=UTC)


def fallback_initialisation(delivery_local_date: date) -> datetime:
    """12:00 UTC on D-2."""

    decision = delivery_local_date - timedelta(days=2)
    return datetime(decision.year, decision.month, decision.day, 12, 0, tzinfo=UTC)


def origin_for(delivery_local_date: date) -> datetime:
    origin, _gate = origin_and_gate(delivery_local_date)
    return origin


def availability_probe(
    *,
    init_time_utc: datetime,
    origin_at_utc: datetime,
    retrieved_at_utc: datetime | None,
    vintage_id: str,
) -> InformationRecord:
    """A forecasting record used only to test the clock.

    ``value`` is a probe, not a grid-cell observation. ``published_at_utc``
    is empty. Archive-write time is not an argument of this function.
    """

    init = as_utc_exact(init_time_utc)
    return InformationRecord(
        series_id="gfs_0p25_dk1_region",
        definition_id=PROBE_DEFINITION,
        delivery_time_utc=as_utc_exact(origin_at_utc),
        value=0.0,
        unit=PROBE_UNIT,
        initialised_at_utc=init,
        published_at_utc=None,
        retrieved_at_utc=None if retrieved_at_utc is None else as_utc_exact(retrieved_at_utc),
        vintage_id=vintage_id,
        earliest_eligible_at_utc=reconstructed_eligible_at(init),
        availability_track="reconstructed",
        availability_evidence=evidence_for(init),
    )


def probe_decision(record: InformationRecord, *, track: AvailabilityTrack) -> ReasonCode:
    """As-of decision for the availability probe at its own origin anchor.

    The probe's ``delivery_time_utc`` is the origin instant used as an anchor.
    It is not a settlement hour.
    """

    if record.origin_at_utc is not None:
        origin = record.origin_at_utc
    else:
        origin = record.delivery_time_utc
    selection = select_asof(
        (record,),
        origin_at_utc=origin,
        delivery_time_utc=record.delivery_time_utc,
        series_id=record.series_id,
        definition_id=record.definition_id,
        unit=record.unit,
        track=track,
    )
    return selection.primary_reason
