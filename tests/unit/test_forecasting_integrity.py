"""Regression tests for point-in-time clock integrity.

These checks sit in front of the unchanged P0, P1 and P2 price benchmarks.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

import pytest

from dk1_power.forecasting.asof import derive_from_inputs, select_asof
from dk1_power.forecasting.contract import AsOfSelection, InformationRecord
from dk1_power.forecasting.harness import walk_forward
from dk1_power.forecasting.models import PersistenceWithErrorQuantiles
from dk1_power.forecasting.origin import delivery_horizon
from dk1_power.forecasting.prices import PriceBook, build_feature_frame
from dk1_power.forecasting.reasons import ReasonCode

ORIGIN = datetime(2024, 6, 1, 9, 0, tzinfo=UTC)
LATER_ORIGIN = datetime(2024, 6, 2, 9, 0, tzinfo=UTC)
DELIVERY = datetime(2024, 6, 2, 22, 0, tzinfo=UTC)
SERIES = "DK1.test_series"
DEFINITION = "test_definition"
UNIT = "EUR/MWh"


def test_record_rejects_eligibility_before_known_publication() -> None:
    published = datetime(2024, 5, 31, 16, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="eligibility precedes publication"):
        _verified(published=published, eligible=published - timedelta(seconds=1))


def test_record_rejects_publication_before_known_initialisation() -> None:
    initialised = datetime(2024, 5, 31, 15, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="publication precedes model initialisation"):
        _verified(
            published=initialised - timedelta(seconds=1),
            eligible=initialised,
            initialised=initialised,
        )


def test_record_rejects_eligibility_before_known_initialisation() -> None:
    initialised = datetime(2024, 5, 31, 15, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="eligibility precedes initialisation"):
        _reconstructed(eligible=initialised - timedelta(seconds=1), initialised=initialised)


def test_late_retrieval_does_not_block_a_reconstructed_archive_vintage() -> None:
    eligible = datetime(2024, 5, 31, 16, 0, tzinfo=UTC)
    retrieved = datetime(2026, 12, 8, 18, 30, tzinfo=UTC)
    record = _reconstructed(eligible=eligible, retrieved=retrieved)
    selected = _select(record, origin=ORIGIN)
    assert selected.selected is not None
    assert selected.selected.retrieved_at_utc == retrieved
    assert selected.selected.published_at_utc is None
    assert selected.primary_reason == ReasonCode.SELECTED


def test_asof_rejects_publication_after_origin_when_eligibility_was_backdated() -> None:
    published = ORIGIN + timedelta(hours=1)
    record = _verified(published=published, eligible=published)
    object.__setattr__(record, "earliest_eligible_at_utc", ORIGIN - timedelta(days=1))
    selected = _select(record, origin=ORIGIN)
    assert selected.selected is None
    assert selected.primary_reason == ReasonCode.FUTURE_VINTAGE


def test_asof_rejects_initialisation_after_origin_when_eligibility_was_backdated() -> None:
    initialised = ORIGIN + timedelta(hours=2)
    record = _reconstructed(eligible=initialised, initialised=initialised)
    object.__setattr__(record, "earliest_eligible_at_utc", ORIGIN - timedelta(hours=3))
    selected = _select(record, origin=ORIGIN)
    assert selected.selected is None
    assert selected.primary_reason == ReasonCode.FUTURE_VINTAGE


def test_subsecond_publication_after_the_origin_stays_ineligible() -> None:
    published = ORIGIN + timedelta(microseconds=1)
    record = _verified(published=published, eligible=published)
    assert record.published_at_utc == published
    assert record.published_at_utc.microsecond == 1
    rejected = _select(record, origin=ORIGIN)
    assert rejected.selected is None
    assert rejected.primary_reason == ReasonCode.FUTURE_VINTAGE
    admitted = _select(_verified(published=ORIGIN, eligible=ORIGIN), origin=ORIGIN)
    assert admitted.selected is not None
    just_before = ORIGIN - timedelta(microseconds=1)
    also_admitted = _select(_verified(published=just_before, eligible=just_before), origin=ORIGIN)
    assert also_admitted.selected is not None


def test_non_finite_values_are_excluded_from_feature_selection() -> None:
    eligible = ORIGIN - timedelta(hours=1)
    for value in (math.nan, math.inf, -math.inf):
        selected = _select(_reconstructed(eligible=eligible, value=value), origin=ORIGIN)
        assert selected.selected is None
        assert selected.primary_reason == ReasonCode.NON_FINITE_VALUE


def test_derived_feature_rejects_an_input_selected_at_a_later_origin() -> None:
    clock = datetime(2024, 6, 1, 18, 0, tzinfo=UTC)
    later = _select(_verified(published=clock, eligible=clock), origin=LATER_ORIGIN)
    assert later.selected is not None
    reused = _derive(later, origin=ORIGIN)
    assert reused.selected is None
    assert reused.primary_reason == ReasonCode.FUTURE_VINTAGE
    fresh = _derive(later, origin=LATER_ORIGIN)
    assert fresh.selected is not None
    assert fresh.selected.earliest_eligible_at_utc == clock


def test_derived_feature_does_not_trust_a_backdated_eligibility_clock() -> None:
    published = ORIGIN + timedelta(minutes=30)
    later = _select(_verified(published=published, eligible=published), origin=LATER_ORIGIN)
    assert later.selected is not None
    object.__setattr__(later.selected, "earliest_eligible_at_utc", ORIGIN - timedelta(days=1))
    derived = _derive(later, origin=ORIGIN)
    assert derived.selected is None
    assert derived.primary_reason == ReasonCode.FUTURE_VINTAGE


def test_derived_feature_rejects_a_non_finite_input_the_caller_marked_selected() -> None:
    record = _reconstructed(eligible=ORIGIN - timedelta(hours=1), value=math.nan)
    handed = AsOfSelection(selected=record, exclusions=(), primary_reason=ReasonCode.SELECTED)
    derived = _derive(handed, origin=ORIGIN)
    assert derived.selected is None
    assert derived.primary_reason == ReasonCode.NON_FINITE_VALUE


def test_reconstructed_price_history_benchmark_is_unchanged() -> None:
    frame = _hourly_prices(date(2024, 3, 1), date(2024, 3, 8), price=-4.5)
    features = build_feature_frame(PriceBook.from_frame(frame), [date(2024, 3, 4)])
    assert (features["lag_utc_24h"] == -4.5).all()
    assert (features["prev_delivery_day_same_clock"] == -4.5).all()
    assert set(features["lag_utc_24h_reason"]) == {ReasonCode.SELECTED.value}
    issued = walk_forward(features, PersistenceWithErrorQuantiles)
    day = issued.loc[issued["delivery_local_date"] == date(2024, 3, 4), "point"]
    assert (day == -4.5).all()


def _select(record: InformationRecord, *, origin: datetime) -> AsOfSelection:
    return select_asof(
        [record],
        origin_at_utc=origin,
        delivery_time_utc=DELIVERY,
        series_id=SERIES,
        definition_id=DEFINITION,
        unit=UNIT,
        track=record.availability_track,
    )


def _derive(selection: AsOfSelection, *, origin: datetime) -> AsOfSelection:
    return derive_from_inputs(
        series_id="derived.feature",
        definition_id=DEFINITION,
        unit=UNIT,
        delivery_time_utc=DELIVERY,
        value=1.0,
        inputs=[selection],
        origin_at_utc=origin,
        vintage_id="derived-integrity",
    )


def _verified(
    *,
    published: datetime,
    eligible: datetime,
    initialised: datetime | None = None,
    value: float = 10.0,
) -> InformationRecord:
    return InformationRecord(
        series_id=SERIES,
        definition_id=DEFINITION,
        delivery_time_utc=DELIVERY,
        value=value,
        unit=UNIT,
        initialised_at_utc=initialised if initialised is not None else published,
        published_at_utc=published,
        retrieved_at_utc=None,
        vintage_id="verified-1",
        earliest_eligible_at_utc=eligible,
        availability_track="verified",
        availability_evidence="test publication timestamp",
    )


def _reconstructed(
    *,
    eligible: datetime | None,
    initialised: datetime | None = None,
    retrieved: datetime | None = None,
    value: float = 10.0,
) -> InformationRecord:
    return InformationRecord(
        series_id=SERIES,
        definition_id=DEFINITION,
        delivery_time_utc=DELIVERY,
        value=value,
        unit=UNIT,
        initialised_at_utc=initialised,
        published_at_utc=None,
        retrieved_at_utc=retrieved,
        vintage_id="reconstructed-1",
        earliest_eligible_at_utc=eligible,
        availability_track="reconstructed",
        availability_evidence="test reconstructed clock",
    )


def _hourly_prices(start: date, end: date, *, price: float):
    import pandas as pd

    rows: list[dict[str, object]] = []
    day = start
    while day < end:
        horizon = delivery_horizon(day)
        for slot in horizon.hourly:
            rows.append(
                {
                    "delivery_time_utc": slot.delivery_time_utc,
                    "price_eur": price,
                    "completeness": "complete",
                    "original_resolution": "PT1H",
                }
            )
        day += timedelta(days=1)
    return pd.DataFrame(rows)
