"""Forecast-output contract for the eleven-node renewable hierarchy.

The contract can carry a base forecast, a reserved reconciled value, quantile
uncertainty, and horizon-specific covariance metadata. This milestone does not
reconcile forecasts and does not estimate a covariance matrix. A training
history shorter than three years is valid when that is the verified sample.

Reconstructed settlement labels are a separate track from verified availability.
They require an explicit publication embargo and a revision-risk disclosure,
because settlement can be revised for months and the warehouse has no vintage.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from dk1_power.data.timestamps import COPENHAGEN, wall_time_in_copenhagen
from dk1_power.forecasting.contract import TRACKS, AvailabilityTrack
from dk1_power.forecasting.origin import as_utc
from dk1_power.research.definitions import FORECAST_COHERENCE_TOLERANCE, renewable_hierarchy_nodes

SETTLEMENT_EMBARGO_RULE_ID = "reconstructed_settlement_08:30_europe_copenhagen_delivery_plus_16_local_days"
SETTLEMENT_EMBARGO_EVIDENCE = (
    "Reconstructed availability for historical settlement training, not verified availability. "
    "A delivery on local date D is treated as eligible at 08:30 Europe/Copenhagen on the local "
    "date D+16, using the long end of the stated 9-15 day publication delay. Settlement may "
    "still be revised for months. This warehouse stores no settlement vintage, so a model "
    "trained on the latest extract under this embargo remains exposed to revision risk. "
    "The verified track stays empty until a vintage with a real availability time is stored."
)
PHYSICAL_UNIT = "MWh"


def hierarchy_series_ids() -> tuple[str, ...]:
    """Bottom, technology, and renewable node names. Not domestic generation."""

    return tuple(node.name for node in renewable_hierarchy_nodes())


def reconstructed_settlement_available_at(delivery_time_utc: datetime) -> datetime:
    """Conservative embargo clock for a future settlement-training track."""

    local_day = wall_time_in_copenhagen(as_utc(delivery_time_utc)).date()
    available_day = local_day + timedelta(days=16)
    local = datetime.combine(available_day, time(8, 30), tzinfo=COPENHAGEN)
    return as_utc(local)


@dataclass(frozen=True)
class PhysicalForecastRecord:
    """One issued physical forecast. Reconciliation is not filled in here."""

    model_id: str
    model_version: str
    series_id: str
    definition_id: str
    node_level: str
    origin_at_utc: datetime
    delivery_time_utc: datetime
    horizon_hours: float
    unit: str
    availability_track: AvailabilityTrack
    availability_evidence: str
    published_at_utc: datetime | None
    training_available_through_utc: datetime | None
    training_label_count: int | None
    base_point: float | None
    reconciled_point: float | None
    quantiles: Mapping[str, float] | None
    covariance_horizon_hours: float | None
    covariance_estimator: str | None
    coherence_gap_mwh: float | None
    coherence_tolerance: float = FORECAST_COHERENCE_TOLERANCE


def issue_base_forecast(
    *,
    model_id: str,
    model_version: str,
    series_id: str,
    definition_id: str,
    node_level: str,
    origin_at_utc: datetime,
    delivery_time_utc: datetime,
    horizon_hours: float,
    availability_track: AvailabilityTrack,
    availability_evidence: str,
    training_available_through_utc: datetime | None,
    training_label_count: int | None,
    base_point: float | None,
    published_at_utc: datetime | None = None,
    quantiles: Mapping[str, float] | None = None,
    covariance_horizon_hours: float | None = None,
    covariance_estimator: str | None = None,
    coherence_gap_mwh: float | None = None,
) -> PhysicalForecastRecord:
    """Validate and return a base forecast. Reconciled values are refused."""

    record = PhysicalForecastRecord(
        model_id=model_id,
        model_version=model_version,
        series_id=series_id,
        definition_id=definition_id,
        node_level=node_level,
        origin_at_utc=as_utc(origin_at_utc),
        delivery_time_utc=as_utc(delivery_time_utc),
        horizon_hours=horizon_hours,
        unit=PHYSICAL_UNIT,
        availability_track=availability_track,
        availability_evidence=availability_evidence,
        published_at_utc=None if published_at_utc is None else as_utc(published_at_utc),
        training_available_through_utc=(
            None if training_available_through_utc is None else as_utc(training_available_through_utc)
        ),
        training_label_count=training_label_count,
        base_point=base_point,
        reconciled_point=None,
        quantiles=None if quantiles is None else dict(quantiles),
        covariance_horizon_hours=covariance_horizon_hours,
        covariance_estimator=covariance_estimator,
        coherence_gap_mwh=coherence_gap_mwh,
    )
    validate_physical_forecast(record)
    return record


def validate_physical_forecast(record: PhysicalForecastRecord) -> None:
    """Reject a record that is not a physical base forecast on the hierarchy."""

    known = set(hierarchy_series_ids())
    if record.series_id not in known:
        raise ValueError(f"{record.series_id} is not a node of the renewable hierarchy")
    if record.unit != PHYSICAL_UNIT:
        raise ValueError("physical forecasts are MWh")
    if "price" in record.series_id.lower() or "eur" in record.unit.lower():
        raise ValueError("prices do not enter the physical forecast contract")
    if record.availability_track not in TRACKS:
        raise ValueError("unknown availability track")
    if not record.availability_evidence.strip():
        raise ValueError("availability evidence is required")
    if record.availability_track == "verified" and record.published_at_utc is None:
        raise ValueError("a verified physical forecast needs a publication timestamp")
    if record.availability_track != "verified" and record.published_at_utc is not None:
        raise ValueError("only the verified track may carry a publication timestamp")
    if record.availability_track == "reconstructed" and "not verified" not in record.availability_evidence.lower():
        raise ValueError("reconstructed physical training must say that it is not verified")
    if record.reconciled_point is not None:
        raise ValueError("reconciliation is not implemented")
    if record.quantiles is not None:
        ordered = [record.quantiles[key] for key in sorted(record.quantiles, key=float)]
        if any(left > right for left, right in zip(ordered, ordered[1:], strict=False)):
            raise ValueError("physical quantiles cross")
    if record.training_label_count is not None and record.training_label_count < 0:
        raise ValueError("training_label_count cannot be negative")
    if record.coherence_tolerance != FORECAST_COHERENCE_TOLERANCE:
        raise ValueError("coherence tolerance must stay at the forecast tolerance of 1e-6")
