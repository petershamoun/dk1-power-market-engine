"""Deterministic as-of selection.

Eligible vintages are those whose earliest eligibility time is at or before
the origin, on an allowed track, with the requested definition and unit.
A known initialisation or publication time after the origin excludes the
vintage even when the eligibility timestamp is earlier. The selected vintage
is the one with the latest eligibility time. Ties keep the lexicographically
smallest vintage id when the values agree. Disagreeing values are a conflict
and select nothing.

Retrieval time is not an availability clock.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime

from dk1_power.forecasting.contract import (
    AsOfSelection,
    AvailabilityTrack,
    Exclusion,
    InformationRecord,
    bind_origin,
    track_allowed,
    weakest_track,
)
from dk1_power.forecasting.origin import as_utc_exact
from dk1_power.forecasting.reasons import ReasonCode


def select_asof(
    records: tuple[InformationRecord, ...] | list[InformationRecord],
    *,
    origin_at_utc: datetime,
    delivery_time_utc: datetime,
    series_id: str,
    definition_id: str,
    unit: str,
    track: AvailabilityTrack,
) -> AsOfSelection:
    """Select the latest vintage of ``series_id`` visible at ``origin_at_utc``."""

    origin = as_utc_exact(origin_at_utc)
    delivery = as_utc_exact(delivery_time_utc)
    exclusions: list[Exclusion] = []
    candidates: list[InformationRecord] = []
    for record in records:
        if record.series_id != series_id or record.delivery_time_utc != delivery:
            continue
        reason = _reject_reason(record, definition_id=definition_id, unit=unit, track=track, origin=origin)
        if reason is None:
            candidates.append(record)
        else:
            exclusions.append(Exclusion(reason=reason, vintage_id=record.vintage_id, series_id=record.series_id))

    if not candidates:
        return AsOfSelection(
            selected=None,
            exclusions=tuple(exclusions),
            primary_reason=_primary_without_candidate(exclusions),
        )

    conflict = _conflicting_ids(candidates)
    if conflict is not None:
        exclusions.extend(conflict)
        return AsOfSelection(
            selected=None,
            exclusions=tuple(exclusions),
            primary_reason=ReasonCode.CONFLICTING_DUPLICATE,
        )

    latest = max(record.earliest_eligible_at_utc for record in candidates if record.earliest_eligible_at_utc)
    winners = [record for record in candidates if record.earliest_eligible_at_utc == latest]
    values = {record.value for record in winners}
    if len(values) != 1:
        for record in winners:
            exclusions.append(
                Exclusion(
                    reason=ReasonCode.CONFLICTING_DUPLICATE,
                    vintage_id=record.vintage_id,
                    series_id=record.series_id,
                    detail="same eligibility time, different values",
                )
            )
        return AsOfSelection(
            selected=None,
            exclusions=tuple(exclusions),
            primary_reason=ReasonCode.CONFLICTING_DUPLICATE,
        )
    chosen = min(winners, key=lambda record: record.vintage_id)
    return AsOfSelection(
        selected=bind_origin(chosen, origin),
        exclusions=tuple(exclusions),
        primary_reason=ReasonCode.SELECTED,
    )


def derive_from_inputs(
    *,
    series_id: str,
    definition_id: str,
    unit: str,
    delivery_time_utc: datetime,
    value: float | None,
    inputs: tuple[AsOfSelection, ...] | list[AsOfSelection],
    origin_at_utc: datetime,
    vintage_id: str,
) -> AsOfSelection:
    """Build a feature whose availability is the latest of its required inputs.

    A missing input leaves the feature missing. Each input is checked again at
    ``origin_at_utc``, so a vintage selected for a later origin is not reused
    when its own clocks are after this origin. The track is the weakest input
    track, so a reconstructed input cannot become a verified feature.
    """

    if not inputs:
        raise ValueError("derived features need at least one input")
    origin = as_utc_exact(origin_at_utc)
    failures = [_input_failure(item, origin) for item in inputs]
    failed = [item for item in failures if item is not None]
    if failed or value is None or not _is_finite_number(value):
        exclusions = [
            Exclusion(
                reason=failure.reason,
                vintage_id=item.selected.vintage_id if item.selected is not None else None,
                series_id=series_id,
                detail=item.primary_reason.value,
            )
            for item, failure in zip(inputs, failures, strict=True)
            if failure is not None
        ]
        if value is None:
            exclusions.append(Exclusion(reason=ReasonCode.MISSING_VALUE, series_id=series_id))
        elif not _is_finite_number(value):
            exclusions.append(Exclusion(reason=ReasonCode.NON_FINITE_VALUE, series_id=series_id))
        return AsOfSelection(
            selected=None,
            exclusions=tuple(exclusions),
            primary_reason=_primary_without_candidate(exclusions),
        )
    selected_inputs = [item.selected for item in inputs if item.selected is not None]
    times = [item.earliest_eligible_at_utc for item in selected_inputs if item.earliest_eligible_at_utc is not None]
    if len(times) != len(selected_inputs):
        return AsOfSelection(
            selected=None,
            exclusions=(Exclusion(reason=ReasonCode.UNKNOWN_AVAILABILITY, series_id=series_id),),
            primary_reason=ReasonCode.UNKNOWN_AVAILABILITY,
        )
    track = weakest_track([item.availability_track for item in selected_inputs])
    evidence = "inherited:" + ",".join(sorted({item.availability_evidence for item in selected_inputs}))
    published = None
    if track == "verified":
        published_times = [item.published_at_utc for item in selected_inputs if item.published_at_utc is not None]
        published = max(published_times) if published_times else None
    record = InformationRecord(
        series_id=series_id,
        definition_id=definition_id,
        delivery_time_utc=delivery_time_utc,
        value=value,
        unit=unit,
        initialised_at_utc=None,
        published_at_utc=published,
        retrieved_at_utc=None,
        vintage_id=vintage_id,
        earliest_eligible_at_utc=max(times),
        availability_track=track,
        availability_evidence=evidence,
    )
    return AsOfSelection(
        selected=bind_origin(record, origin_at_utc),
        exclusions=(),
        primary_reason=ReasonCode.SELECTED,
    )


def _reject_reason(
    record: InformationRecord,
    *,
    definition_id: str,
    unit: str,
    track: AvailabilityTrack,
    origin: datetime,
) -> ReasonCode | None:
    if record.definition_id != definition_id:
        return ReasonCode.INCOMPATIBLE_DEFINITION
    if record.unit != unit:
        return ReasonCode.INCOMPATIBLE_UNIT
    if record.value is None:
        return ReasonCode.MISSING_VALUE
    if not _is_finite_number(record.value):
        return ReasonCode.NON_FINITE_VALUE
    if not track_allowed(record.availability_track, track):
        return ReasonCode.TRACK_NOT_ALLOWED
    return _clock_failure(record, origin)


def _clock_failure(record: InformationRecord, origin: datetime) -> ReasonCode | None:
    """Reject a known initialisation or publication time after ``origin``.

    The eligibility timestamp is checked as well. An earlier eligibility time
    does not override a later known initialisation or publication time.
    Retrieval time is ignored.
    """

    if record.initialised_at_utc is not None and record.initialised_at_utc > origin:
        return ReasonCode.FUTURE_VINTAGE
    if record.published_at_utc is not None and record.published_at_utc > origin:
        return ReasonCode.FUTURE_VINTAGE
    if record.earliest_eligible_at_utc is None:
        return ReasonCode.UNKNOWN_AVAILABILITY
    if record.earliest_eligible_at_utc > origin:
        return ReasonCode.FUTURE_VINTAGE
    return None


def _input_failure(selection: AsOfSelection, origin: datetime) -> Exclusion | None:
    """Re-check one derived input at ``origin``. Do not trust the caller."""

    record = selection.selected
    if record is None or record.value is None:
        return Exclusion(
            reason=ReasonCode.MISSING_INPUT,
            vintage_id=None if record is None else record.vintage_id,
            series_id=None if record is None else record.series_id,
            detail=selection.primary_reason.value,
        )
    if not _is_finite_number(record.value):
        return Exclusion(
            reason=ReasonCode.NON_FINITE_VALUE,
            vintage_id=record.vintage_id,
            series_id=record.series_id,
            detail="non-finite input",
        )
    clock = _clock_failure(record, origin)
    if clock is None:
        return None
    return Exclusion(
        reason=clock,
        vintage_id=record.vintage_id,
        series_id=record.series_id,
        detail=selection.primary_reason.value,
    )


def _is_finite_number(value: float | None) -> bool:
    return value is not None and math.isfinite(value)


def _conflicting_ids(candidates: list[InformationRecord]) -> list[Exclusion] | None:
    grouped: dict[str, list[InformationRecord]] = defaultdict(list)
    for record in candidates:
        grouped[record.vintage_id].append(record)
    exclusions: list[Exclusion] = []
    for vintage_id, group in grouped.items():
        values = {record.value for record in group}
        times = {record.earliest_eligible_at_utc for record in group}
        if len(values) > 1 or len(times) > 1:
            exclusions.append(
                Exclusion(
                    reason=ReasonCode.CONFLICTING_DUPLICATE,
                    vintage_id=vintage_id,
                    series_id=group[0].series_id,
                    detail="duplicate vintage id with different value or eligibility time",
                )
            )
    if exclusions:
        return exclusions
    return None


def _primary_without_candidate(exclusions: list[Exclusion]) -> ReasonCode:
    if not exclusions:
        return ReasonCode.NO_ELIGIBLE_VINTAGE
    reasons = {item.reason for item in exclusions}
    if len(reasons) == 1:
        return exclusions[0].reason
    return ReasonCode.NO_ELIGIBLE_VINTAGE
