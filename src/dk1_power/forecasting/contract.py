"""Point-in-time information records.

Three tracks stay distinct. A reconstructed clock is never rewritten as a
verified publication time. An ex-post record remains ex post. Retrieval time
is stored as retrieval time and is not an availability clock.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from dk1_power.forecasting.origin import as_utc_exact, elapsed_hours
from dk1_power.forecasting.reasons import ReasonCode

AvailabilityTrack = Literal["verified", "reconstructed", "ex_post"]
TRACKS: tuple[AvailabilityTrack, ...] = ("verified", "reconstructed", "ex_post")
# Higher rank is weaker information. A derived feature keeps the weakest input.
_TRACK_RANK: dict[AvailabilityTrack, int] = {"verified": 0, "reconstructed": 1, "ex_post": 2}


@dataclass(frozen=True)
class InformationRecord:
    """One vintage of one series at one delivery instant."""

    series_id: str
    definition_id: str
    delivery_time_utc: datetime
    value: float | None
    unit: str
    initialised_at_utc: datetime | None
    published_at_utc: datetime | None
    retrieved_at_utc: datetime | None
    vintage_id: str
    earliest_eligible_at_utc: datetime | None
    availability_track: AvailabilityTrack
    availability_evidence: str
    origin_at_utc: datetime | None = None
    horizon_hours: float | None = None

    def __post_init__(self) -> None:
        if self.availability_track not in TRACKS:
            raise ValueError(f"unknown availability track {self.availability_track!r}")
        if self.availability_track == "verified" and self.published_at_utc is None:
            raise ValueError("a verified record needs a publication timestamp")
        if self.availability_track == "verified" and self.earliest_eligible_at_utc is None:
            raise ValueError("a verified record needs an eligibility timestamp")
        if self.availability_track != "verified" and self.published_at_utc is not None:
            raise ValueError("only the verified track may carry a publication timestamp")
        object.__setattr__(self, "delivery_time_utc", as_utc_exact(self.delivery_time_utc))
        for name in (
            "initialised_at_utc",
            "published_at_utc",
            "retrieved_at_utc",
            "earliest_eligible_at_utc",
            "origin_at_utc",
        ):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, as_utc_exact(value))
        _reject_inconsistent_clocks(self)


@dataclass(frozen=True)
class Exclusion:
    """One vintage, or one derived input, left out of the information set."""

    reason: ReasonCode
    vintage_id: str | None = None
    series_id: str | None = None
    detail: str = ""


@dataclass(frozen=True)
class AsOfSelection:
    """The vintage visible at an origin, or an explicit failure."""

    selected: InformationRecord | None
    exclusions: tuple[Exclusion, ...]
    primary_reason: ReasonCode

    @property
    def value(self) -> float | None:
        if self.selected is None:
            return None
        return self.selected.value


def track_allowed(record_track: AvailabilityTrack, requested: AvailabilityTrack) -> bool:
    """True when ``record_track`` may be read by a query for ``requested``.

    Verified information may be used on the reconstructed track. Reconstructed
    information may not be used on the verified track. Ex-post information is
    visible only to an ex-post query.
    """

    if requested == "ex_post":
        return True
    if requested == "reconstructed":
        return record_track in {"verified", "reconstructed"}
    return record_track == "verified"


def weakest_track(tracks: tuple[AvailabilityTrack, ...] | list[AvailabilityTrack]) -> AvailabilityTrack:
    """The least confirmed track among inputs. Never promotes a weaker input."""

    if not tracks:
        raise ValueError("tracks must not be empty")
    return max(tracks, key=lambda track: _TRACK_RANK[track])


def bind_origin(record: InformationRecord, origin_at_utc: datetime) -> InformationRecord:
    """Attach the decision time and the exact elapsed horizon."""

    origin = as_utc_exact(origin_at_utc)
    return replace(
        record,
        origin_at_utc=origin,
        horizon_hours=elapsed_hours(origin, record.delivery_time_utc),
    )


def _reject_inconsistent_clocks(record: InformationRecord) -> None:
    """Reject a known clock that precedes another known clock.

    Retrieval time is not part of this order. An archive can be downloaded
    long after the historical origin.
    """

    initialised = record.initialised_at_utc
    published = record.published_at_utc
    eligible = record.earliest_eligible_at_utc
    if initialised is not None and published is not None and published < initialised:
        raise ValueError("publication precedes model initialisation")
    if published is not None and eligible is not None and eligible < published:
        raise ValueError("eligibility precedes publication")
    if initialised is not None and eligible is not None and eligible < initialised:
        raise ValueError("eligibility precedes initialisation")
