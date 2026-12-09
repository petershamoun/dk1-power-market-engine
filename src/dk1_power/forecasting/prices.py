"""DK1 hourly price features visible at a day-ahead origin.

The canonical modelling series is the existing hourly EUR price. Through the
hour starting 2025-09-30 21:00 UTC that series is the native Elspot price.
From 2025-09-30 22:00 UTC it is the arithmetic mean of four quarter-hour
prices. Incomplete hours stay missing.

Historical auction prices use a reconstructed availability rule. The rule is
not a verified publication timestamp, and the warehouse retrieval time is
not written into that field.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import pandas as pd

from dk1_power.data.timestamps import (
    COPENHAGEN,
    DAYAHEAD_FIRST_QUARTER_UTC,
    ELSPOT_FINAL_HOUR_UTC,
    wall_time_in_copenhagen,
)
from dk1_power.forecasting.asof import derive_from_inputs, select_asof
from dk1_power.forecasting.calendar import calendar_feature_values
from dk1_power.forecasting.contract import AsOfSelection, InformationRecord
from dk1_power.forecasting.origin import DeliveryHorizon, as_utc, delivery_horizon
from dk1_power.forecasting.reasons import ReasonCode
from dk1_power.research.definitions import meteorological_season

PRICE_SERIES_ID = "DK1.price_hour_eur"
PRICE_DEFINITION_ID = "dk1_hourly_price_eur_mwh"
PRICE_UNIT = "EUR/MWh"
# After noon local gate closure, and after 14:00 CET, in both winter and summer.
# 18:00 Europe/Copenhagen is 17:00 CET in summer and 18:00 CET in winter.
PUBLICATION_RULE_ID = "reconstructed_day_ahead_auction_18:00_europe_copenhagen_d_minus_1"
PUBLICATION_EVIDENCE = (
    "Reconstructed availability, not a verified publication timestamp. "
    "A DK1 day-ahead price for local delivery date D is treated as known at "
    "18:00 Europe/Copenhagen on D-1. That instant is after noon local gate "
    "closure and after the Energinet 13:00-14:00 CET pickup window in both "
    "standard time and daylight time. It is not the delivery timestamp. "
    "Retrieval time is not used."
)
UTC_LAGS: tuple[int, ...] = (24, 48, 168)
ROLL_WINDOWS: tuple[int, ...] = (24, 168)
PRICE_FEATURE_COLUMNS: tuple[str, ...] = (
    "lag_utc_24h",
    "lag_utc_48h",
    "lag_utc_168h",
    "prev_delivery_day_same_clock",
    "prev_week_same_clock",
    "roll_mean_24",
    "roll_mean_168",
    "roll_std_168",
)
CALENDAR_FEATURE_COLUMNS: tuple[str, ...] = (
    "sin_local_hour",
    "cos_local_hour",
    "sin_local_hour_2",
    "cos_local_hour_2",
    "sin_day_of_year",
    "cos_day_of_year",
    "sin_weekday",
    "cos_weekday",
    "is_public_holiday",
    "is_constitution_day",
    "is_daylight_time",
    "is_clock_change_day",
    "local_hour_occurrence",
    "is_quarter_hour_regime",
)
MODEL_FEATURE_COLUMNS: tuple[str, ...] = PRICE_FEATURE_COLUMNS + CALENDAR_FEATURE_COLUMNS


@dataclass(frozen=True)
class PriceObservation:
    """One hourly EUR price as stored, plus the reconstructed availability clock."""

    delivery_time_utc: datetime
    price_eur: float | None
    completeness: str
    original_resolution: str | None
    retrieved_at_utc: datetime | None
    vintage_id: str
    market_resolution: str


def market_resolution(delivery_time_utc: datetime) -> str:
    """Which hourly convention applies at this delivery instant."""

    instant = as_utc(delivery_time_utc)
    if instant <= ELSPOT_FINAL_HOUR_UTC:
        return "native_hourly"
    if instant >= DAYAHEAD_FIRST_QUARTER_UTC:
        return "quarter_hour_arithmetic_mean"
    return "unsupported_gap"


def reconstructed_auction_available_at(delivery_time_utc: datetime) -> datetime:
    """18:00 Europe/Copenhagen on the civil day before the delivery date."""

    local_day = wall_time_in_copenhagen(as_utc(delivery_time_utc)).date()
    previous = local_day - timedelta(days=1)
    local = datetime.combine(previous, time(18, 0), tzinfo=COPENHAGEN)
    return as_utc(local)


def price_vintage(observation: PriceObservation) -> InformationRecord | None:
    """A reconstructed vintage for a complete finite price.

    Incomplete hours and null prices produce no vintage. ``retrieved_at`` is
    retained and is not copied into the eligibility or publication fields.
    """

    if observation.completeness != "complete" or observation.price_eur is None:
        return None
    if not math.isfinite(observation.price_eur):
        return None
    return InformationRecord(
        series_id=PRICE_SERIES_ID,
        definition_id=PRICE_DEFINITION_ID,
        delivery_time_utc=observation.delivery_time_utc,
        value=float(observation.price_eur),
        unit=PRICE_UNIT,
        initialised_at_utc=None,
        published_at_utc=None,
        retrieved_at_utc=observation.retrieved_at_utc,
        vintage_id=observation.vintage_id,
        earliest_eligible_at_utc=reconstructed_auction_available_at(observation.delivery_time_utc),
        availability_track="reconstructed",
        availability_evidence=PUBLICATION_EVIDENCE,
    )


class PriceBook:
    """Indexed complete hourly prices. Missing hours are absent, not zero."""

    def __init__(self, observations: list[PriceObservation]) -> None:
        self.observations = observations
        self._vintages: dict[datetime, list[InformationRecord]] = defaultdict(list)
        for observation in observations:
            vintage = price_vintage(observation)
            if vintage is None:
                continue
            self._vintages[as_utc(observation.delivery_time_utc)].append(vintage)
        self._ordered_times = tuple(sorted(self._vintages))

    @classmethod
    def from_frame(cls, frame: pd.DataFrame) -> PriceBook:
        if "delivery_time_utc" not in frame.columns or "price_eur" not in frame.columns:
            raise ValueError("price frame needs delivery_time_utc and price_eur")
        observations: list[PriceObservation] = []
        for index, row in frame.iterrows():
            delivery = _row_time(row["delivery_time_utc"])
            raw_price = row["price_eur"]
            price = None if _is_missing(raw_price) else float(raw_price)
            completeness = (
                str(row["completeness"])
                if "completeness" in frame.columns
                else ("complete" if price is not None else "incomplete")
            )
            resolution = None
            if "original_resolution" in frame.columns and not _is_missing(row["original_resolution"]):
                resolution = str(row["original_resolution"])
            retrieved = None
            if "retrieved_at_utc" in frame.columns and not _is_missing(row["retrieved_at_utc"]):
                retrieved = _row_time(row["retrieved_at_utc"])
            if "vintage_id" in frame.columns and not _is_missing(row["vintage_id"]):
                vintage_id = str(row["vintage_id"])
            else:
                vintage_id = f"hourly-{index}"
            observations.append(
                PriceObservation(
                    delivery_time_utc=delivery,
                    price_eur=price,
                    completeness=completeness,
                    original_resolution=resolution,
                    retrieved_at_utc=retrieved,
                    vintage_id=vintage_id,
                    market_resolution=market_resolution(delivery),
                )
            )
        return cls(observations)

    def vintages_at(self, delivery_time_utc: datetime) -> list[InformationRecord]:
        return list(self._vintages.get(as_utc(delivery_time_utc), []))


def build_feature_frame(book: PriceBook, delivery_dates: list[date]) -> pd.DataFrame:
    """One row per hourly delivery interval on the requested local dates."""

    rows: list[dict[str, object]] = []
    for local_day in delivery_dates:
        horizon = delivery_horizon(local_day)
        rolling = _rolling_features(book, horizon)
        for slot in horizon.hourly:
            rows.append(_feature_row(book, horizon, slot, rolling))
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    return frame.sort_values(["origin_at_utc", "delivery_time_utc"]).reset_index(drop=True)


def previous_delivery_day_profile(
    book: PriceBook,
    delivery_local_date: date,
    *,
    track: str = "reconstructed",
) -> dict[tuple[int, int], AsOfSelection]:
    """Prices on the previous local date, keyed by hour and occurrence.

    Each hour is selected on its own. A missing hour is not filled from a neighbour.
    """

    if track not in {"verified", "reconstructed", "ex_post"}:
        raise ValueError("track must be verified, reconstructed, or ex_post")
    horizon = delivery_horizon(delivery_local_date)
    previous = delivery_horizon(delivery_local_date - timedelta(days=1))
    profile: dict[tuple[int, int], AsOfSelection] = {}
    for slot in previous.hourly:
        profile[(slot.local_hour, slot.local_hour_occurrence)] = select_asof(
            book.vintages_at(slot.delivery_time_utc),
            origin_at_utc=horizon.origin_at_utc,
            delivery_time_utc=slot.delivery_time_utc,
            series_id=PRICE_SERIES_ID,
            definition_id=PRICE_DEFINITION_ID,
            unit=PRICE_UNIT,
            track=track,  # type: ignore[arg-type]
        )
    return profile


def _feature_row(
    book: PriceBook,
    horizon: DeliveryHorizon,
    slot: object,
    rolling: dict[str, object],
) -> dict[str, object]:
    from dk1_power.forecasting.origin import TimedDelivery

    if not isinstance(slot, TimedDelivery):
        raise TypeError("slot must be a timed delivery")
    regime = market_resolution(slot.delivery_time_utc)
    row: dict[str, object] = {
        "origin_at_utc": horizon.origin_at_utc,
        "gate_closure_at_utc": horizon.gate_closure_at_utc,
        "delivery_time_utc": slot.delivery_time_utc,
        "delivery_local_date": horizon.delivery_local_date,
        "horizon_hours": slot.horizon_hours,
        "local_hour": slot.local_hour,
        "local_minute": slot.local_minute,
        "local_hour_occurrence": slot.local_hour_occurrence,
        "weekday": horizon.delivery_local_date.weekday(),
        "season": meteorological_season(horizon.delivery_local_date.month),
        "local_year": horizon.delivery_local_date.year,
        "market_resolution": regime,
        "hour_count": horizon.hour_count,
        "origin_rule_id": horizon.origin_rule_id,
        "publication_rule_id": PUBLICATION_RULE_ID,
    }
    row.update(
        calendar_feature_values(
            slot,
            hour_count=horizon.hour_count,
            quarter_hour_regime=regime == "quarter_hour_arithmetic_mean",
        )
    )
    for lag in UTC_LAGS:
        selection = _utc_lag(book, horizon, slot, lag)
        name = f"lag_utc_{lag}h"
        row[name] = selection.value
        row[f"{name}_reason"] = selection.primary_reason.value
        row[f"{name}_track"] = None if selection.selected is None else selection.selected.availability_track
        row[f"{name}_eligible_at"] = None if selection.selected is None else selection.selected.earliest_eligible_at_utc
    same_day = _aligned_clock(book, horizon, slot, days_back=1)
    previous_week = _aligned_clock(book, horizon, slot, days_back=7)
    row["prev_delivery_day_same_clock"] = same_day.value
    row["prev_delivery_day_same_clock_reason"] = same_day.primary_reason.value
    row["prev_week_same_clock"] = previous_week.value
    row["prev_week_same_clock_reason"] = previous_week.primary_reason.value
    row.update(rolling)
    target = select_asof(
        book.vintages_at(slot.delivery_time_utc),
        origin_at_utc=horizon.origin_at_utc,
        delivery_time_utc=slot.delivery_time_utc,
        series_id=PRICE_SERIES_ID,
        definition_id=PRICE_DEFINITION_ID,
        unit=PRICE_UNIT,
        track="ex_post",
    )
    # The target auction is after the origin on the reconstructed clock.
    # Ex-post selection still rejects a future eligibility time, so the label
    # is read from the vintage value directly and its availability is stored
    # separately for the training cutoff.
    vintage = _single_complete(book, slot.delivery_time_utc)
    row["target_price_eur"] = None if vintage is None else vintage.value
    row["label_available_at_utc"] = None if vintage is None else vintage.earliest_eligible_at_utc
    row["target_excluded_at_origin_reason"] = target.primary_reason.value
    return row


def _utc_lag(book: PriceBook, horizon: DeliveryHorizon, slot: object, lag_hours: int) -> AsOfSelection:
    from dk1_power.forecasting.origin import TimedDelivery

    if not isinstance(slot, TimedDelivery):
        raise TypeError("slot must be a timed delivery")
    lagged = as_utc(slot.delivery_time_utc - timedelta(hours=lag_hours))
    lagged_day = wall_time_in_copenhagen(lagged).date()
    if lagged_day == horizon.delivery_local_date:
        return AsOfSelection(
            selected=None,
            exclusions=(),
            primary_reason=ReasonCode.TARGET_DAY_LAG,
        )
    return select_asof(
        book.vintages_at(lagged),
        origin_at_utc=horizon.origin_at_utc,
        delivery_time_utc=lagged,
        series_id=PRICE_SERIES_ID,
        definition_id=PRICE_DEFINITION_ID,
        unit=PRICE_UNIT,
        track="reconstructed",
    )


def _aligned_clock(book: PriceBook, horizon: DeliveryHorizon, slot: object, *, days_back: int) -> AsOfSelection:
    from dk1_power.forecasting.origin import TimedDelivery

    if not isinstance(slot, TimedDelivery):
        raise TypeError("slot must be a timed delivery")
    previous_day = horizon.delivery_local_date - timedelta(days=days_back)
    previous = delivery_horizon(previous_day)
    match = next(
        (
            item
            for item in previous.hourly
            if item.local_hour == slot.local_hour and item.local_hour_occurrence == slot.local_hour_occurrence
        ),
        None,
    )
    if match is None:
        return AsOfSelection(selected=None, exclusions=(), primary_reason=ReasonCode.LAG_NOT_OBSERVED)
    return select_asof(
        book.vintages_at(match.delivery_time_utc),
        origin_at_utc=horizon.origin_at_utc,
        delivery_time_utc=match.delivery_time_utc,
        series_id=PRICE_SERIES_ID,
        definition_id=PRICE_DEFINITION_ID,
        unit=PRICE_UNIT,
        track="reconstructed",
    )


def _rolling_features(book: PriceBook, horizon: DeliveryHorizon) -> dict[str, object]:
    """Trailing complete hours strictly before the target local date.

    A gap inside the trailing clock window leaves the statistic missing.
    The availability time is the latest input in that window.
    """

    first = horizon.hourly[0].delivery_time_utc
    result: dict[str, object] = {}
    for window in ROLL_WINDOWS:
        start = first - timedelta(hours=window)
        instants = [instant for instant in book._ordered_times if start <= instant < first]
        expected = [start + timedelta(hours=offset) for offset in range(window)]
        selections = [
            select_asof(
                book.vintages_at(instant),
                origin_at_utc=horizon.origin_at_utc,
                delivery_time_utc=instant,
                series_id=PRICE_SERIES_ID,
                definition_id=PRICE_DEFINITION_ID,
                unit=PRICE_UNIT,
                track="reconstructed",
            )
            for instant in expected
        ]
        values = [item.value for item in selections]
        name_mean = f"roll_mean_{window}"
        if window == 168:
            result["roll_std_168_reason"] = ReasonCode.SELECTED.value
        if any(value is None for value in values) or len(instants) != window or len(expected) != len(selections):
            result[name_mean] = None
            result[f"{name_mean}_reason"] = ReasonCode.INSUFFICIENT_HISTORY.value
            if window == 168:
                result["roll_std_168"] = None
                result["roll_std_168_reason"] = ReasonCode.INSUFFICIENT_HISTORY.value
            continue
        numeric = [float(value) for value in values if value is not None]
        derived = derive_from_inputs(
            series_id=f"{PRICE_SERIES_ID}.roll_mean_{window}",
            definition_id=PRICE_DEFINITION_ID,
            unit=PRICE_UNIT,
            delivery_time_utc=first,
            value=sum(numeric) / len(numeric),
            inputs=selections,
            origin_at_utc=horizon.origin_at_utc,
            vintage_id=f"roll-mean-{window}-{first.isoformat()}",
        )
        result[name_mean] = derived.value
        result[f"{name_mean}_reason"] = derived.primary_reason.value
        result[f"{name_mean}_eligible_at"] = (
            None if derived.selected is None else derived.selected.earliest_eligible_at_utc
        )
        result[f"{name_mean}_track"] = None if derived.selected is None else derived.selected.availability_track
        if window == 168:
            center = sum(numeric) / len(numeric)
            variance = sum((value - center) ** 2 for value in numeric) / len(numeric)
            std = derive_from_inputs(
                series_id=f"{PRICE_SERIES_ID}.roll_std_168",
                definition_id=PRICE_DEFINITION_ID,
                unit=PRICE_UNIT,
                delivery_time_utc=first,
                value=math.sqrt(variance),
                inputs=selections,
                origin_at_utc=horizon.origin_at_utc,
                vintage_id=f"roll-std-168-{first.isoformat()}",
            )
            result["roll_std_168"] = std.value
            result["roll_std_168_reason"] = std.primary_reason.value
    return result


def _single_complete(book: PriceBook, delivery_time_utc: datetime) -> InformationRecord | None:
    vintages = book.vintages_at(delivery_time_utc)
    if len(vintages) != 1:
        return None
    return vintages[0]


def _row_time(value: object) -> datetime:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        raise ValueError("price timestamps must be timezone-aware UTC")
    return as_utc(stamp.to_pydatetime())


def _is_missing(value: object) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except TypeError:
        return False
