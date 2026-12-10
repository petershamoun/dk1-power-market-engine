"""Point-in-time neighbour prices, spreads, dispersion and negative-price flags.

Every lag is an earlier Danish delivery date, and that date's reconstructed
auction clock is at or before the 11:00 origin. The target delivery day's
auction is not a predictor. A missing price stays missing.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, datetime, timedelta

import pandas as pd

from cross_market.catalog import (
    CLOCK_LAGS,
    FEATURE_SET_ID,
    SPREAD_DEFINITION,
    UTC_LAGS,
    level_name,
    negative_name,
    spread_name,
)
from cross_market.factors import AUDIT_DK1_LAG24, RegionalFactor, fit_regional_factor
from cross_market.panel import coerce_hourly_frame
from cross_market.topology import DK1_ZONE
from dk1_power.data.timestamps import wall_time_in_copenhagen
from dk1_power.forecasting.asof import derive_from_inputs, select_asof
from dk1_power.forecasting.contract import AsOfSelection, InformationRecord
from dk1_power.forecasting.origin import ORIGIN_RULE_ID, TimedDelivery, as_utc, delivery_horizon
from dk1_power.forecasting.periods import period_name
from dk1_power.forecasting.prices import (
    PRICE_DEFINITION_ID,
    PRICE_SERIES_ID,
    PRICE_UNIT,
    PUBLICATION_RULE_ID,
    PriceBook,
    market_resolution,
)
from dk1_power.forecasting.reasons import ReasonCode
from dk1_power.research.definitions import meteorological_season
from market_data.plan import NEIGHBOUR_ZONES

NEIGHBOUR_DEFINITION_ID = "neighbour_hourly_price_eur_mwh"
NEIGHBOUR_EVIDENCE = (
    "Reconstructed availability, not a verified publication timestamp. "
    "The rule id is the DK1 rule "
    f"{PUBLICATION_RULE_ID}. "
    "A day-ahead price for local delivery date D is treated as known at "
    "18:00 Europe/Copenhagen on D-1. DK2, DE, NO2, SE3 and SE4 clear in the same "
    "SDAC auction as DK1, so a neighbour price for delivery date D is not eligible "
    "at the 11:00 origin on D-1. Retrieval time is not a publication time. "
    "The original publication timestamp is unknown."
)


class ZoneBook:
    """Complete hourly prices for one bidding zone. Missing hours are absent."""

    def __init__(self, zone: str, observations: list[tuple[datetime, InformationRecord]]) -> None:
        self.zone = zone
        self._vintages: dict[datetime, list[InformationRecord]] = defaultdict(list)
        for instant, record in observations:
            self._vintages[as_utc(instant)].append(record)

    def vintages_at(self, delivery_time_utc: datetime) -> list[InformationRecord]:
        return list(self._vintages.get(as_utc(delivery_time_utc), []))


def build_feature_frame(
    dk1: pd.DataFrame,
    neighbours: pd.DataFrame,
    delivery_dates: list[date],
    *,
    training_end: date | None = None,
) -> tuple[pd.DataFrame, RegionalFactor]:
    """One row per DK1 hourly delivery on the requested local dates.

    The regional factor is fit after the lags exist, on specification-window
    rows only. Pass ``training_end`` only to stop earlier than 1 January 2024.
    """

    dk1_frame = coerce_hourly_frame(dk1, expected_area=DK1_ZONE)
    neighbour_frame = coerce_hourly_frame(neighbours, expected_area=None)
    dk1_book = PriceBook.from_frame(dk1_frame)
    books = {zone: _zone_book(neighbour_frame, zone) for zone in NEIGHBOUR_ZONES}
    rows = [_feature_row(dk1_book, books, local_day) for local_day in delivery_dates]
    frame = pd.DataFrame([item for day_rows in rows for item in day_rows])
    if frame.empty:
        factor = fit_regional_factor(_empty_factor_frame(), training_end=training_end or date(2024, 1, 1))
        return frame, factor
    frame = frame.sort_values(["origin_at_utc", "delivery_time_utc"]).reset_index(drop=True)
    factor = fit_regional_factor(frame, training_end=training_end) if training_end else fit_regional_factor(frame)
    _attach_factor(frame, factor)
    return frame, factor


def coverage_diagnostics(frame: pd.DataFrame) -> pd.DataFrame:
    """Null counts for the stable feature names. A null is not a zero."""

    from cross_market.catalog import FEATURE_CATALOG

    rows: list[dict[str, object]] = []
    total = int(len(frame))
    for spec in FEATURE_CATALOG:
        if spec.name not in frame.columns:
            continue
        nulls = int(frame[spec.name].isna().sum())
        rows.append(
            {
                "feature": spec.name,
                "unit": spec.unit,
                "family": spec.family,
                "rows": total,
                "non_null": total - nulls,
                "nulls": nulls,
                "null_share": None if total == 0 else nulls / total,
            }
        )
    return pd.DataFrame(rows)


def _feature_row(
    dk1_book: PriceBook,
    books: dict[str, ZoneBook],
    local_day: date,
) -> list[dict[str, object]]:
    horizon = delivery_horizon(local_day)
    rows: list[dict[str, object]] = []
    for slot in horizon.hourly:
        row: dict[str, object] = {
            "origin_at_utc": horizon.origin_at_utc,
            "gate_closure_at_utc": horizon.gate_closure_at_utc,
            "delivery_time_utc": slot.delivery_time_utc,
            "delivery_local_date": horizon.delivery_local_date,
            "horizon_hours": slot.horizon_hours,
            "local_hour": slot.local_hour,
            "local_hour_occurrence": slot.local_hour_occurrence,
            "season": meteorological_season(local_day.month),
            "period": period_name(local_day),
            "market_resolution": market_resolution(slot.delivery_time_utc),
            "hour_count": horizon.hour_count,
            "origin_rule_id": horizon.origin_rule_id or ORIGIN_RULE_ID,
            "publication_rule_id": PUBLICATION_RULE_ID,
            "availability_track": "reconstructed",
            "feature_set_id": FEATURE_SET_ID,
            "spread_definition": SPREAD_DEFINITION,
            "price_unit": PRICE_UNIT,
        }
        dk1_lags = {
            label: _utc_or_clock(dk1_book, horizon.origin_at_utc, slot, label, hours, series="dk1")
            for label, hours in _lag_plan()
        }
        for label, selection in dk1_lags.items():
            if label == "lag24h":
                _write(row, AUDIT_DK1_LAG24, selection)
        for zone in NEIGHBOUR_ZONES:
            zone_lags = {
                label: _utc_or_clock(books[zone], horizon.origin_at_utc, slot, label, hours, series=zone)
                for label, hours in _lag_plan()
            }
            for label, selection in zone_lags.items():
                _write(row, level_name(zone, label), selection)
                _write_spread(row, spread_name(zone, label), slot, dk1_lags[label], selection, horizon.origin_at_utc)
            _write_negative(row, negative_name(zone), zone_lags["lag24h"])
        _write_negative(row, negative_name(DK1_ZONE), dk1_lags["lag24h"])
        neighbour_lag24 = {zone: _read_written(row, level_name(zone, "lag24h")) for zone in NEIGHBOUR_ZONES}
        _write_cross_section(row, dk1_lags["lag24h"], neighbour_lag24)
        vintage = _target_label(dk1_book, slot.delivery_time_utc)
        excluded = _utc_or_clock(dk1_book, horizon.origin_at_utc, slot, "target", 0, series="dk1", target_probe=True)
        row["target_price_eur"] = None if vintage is None else vintage.value
        row["label_available_at_utc"] = None if vintage is None else vintage.earliest_eligible_at_utc
        row["target_excluded_at_origin_reason"] = excluded.primary_reason.value
        rows.append(row)
    return rows


def _lag_plan() -> tuple[tuple[str, int], ...]:
    utc = tuple((f"lag{hours}h", hours) for hours in UTC_LAGS)
    clock = tuple((label, days * 24) for label, days in CLOCK_LAGS)
    return utc + clock


def _utc_or_clock(
    book: PriceBook | ZoneBook,
    origin_at: datetime,
    slot: TimedDelivery,
    label: str,
    hours: int,
    *,
    series: str,
    target_probe: bool = False,
) -> AsOfSelection:
    if target_probe:
        return select_asof(
            book.vintages_at(slot.delivery_time_utc),
            origin_at_utc=origin_at,
            delivery_time_utc=slot.delivery_time_utc,
            series_id=_series_id(series),
            definition_id=_definition_id(series),
            unit=PRICE_UNIT,
            track="reconstructed",
        )
    if label in {"prev_day", "prev_week"}:
        return _aligned_clock(book, origin_at, slot, days_back=1 if label == "prev_day" else 7, series=series)
    lagged = as_utc(slot.delivery_time_utc - timedelta(hours=hours))
    if wall_time_in_copenhagen(lagged).date() == slot.local_date:
        return AsOfSelection(selected=None, exclusions=(), primary_reason=ReasonCode.TARGET_DAY_LAG)
    return select_asof(
        book.vintages_at(lagged),
        origin_at_utc=origin_at,
        delivery_time_utc=lagged,
        series_id=_series_id(series),
        definition_id=_definition_id(series),
        unit=PRICE_UNIT,
        track="reconstructed",
    )


def _aligned_clock(
    book: PriceBook | ZoneBook,
    origin_at: datetime,
    slot: TimedDelivery,
    *,
    days_back: int,
    series: str,
) -> AsOfSelection:
    previous = delivery_horizon(slot.local_date - timedelta(days=days_back))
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
    if match.local_date >= slot.local_date:
        return AsOfSelection(selected=None, exclusions=(), primary_reason=ReasonCode.TARGET_DAY_LAG)
    return select_asof(
        book.vintages_at(match.delivery_time_utc),
        origin_at_utc=origin_at,
        delivery_time_utc=match.delivery_time_utc,
        series_id=_series_id(series),
        definition_id=_definition_id(series),
        unit=PRICE_UNIT,
        track="reconstructed",
    )


def _write(row: dict[str, object], name: str, selection: AsOfSelection) -> None:
    row[name] = selection.value
    row[f"{name}_reason"] = selection.primary_reason.value
    selected = selection.selected
    row[f"{name}_eligible_at"] = None if selected is None else selected.earliest_eligible_at_utc
    row[f"{name}_track"] = None if selected is None else selected.availability_track


def _write_spread(
    row: dict[str, object],
    name: str,
    slot: TimedDelivery,
    dk1_selection: AsOfSelection,
    neighbour_selection: AsOfSelection,
    origin_at: datetime,
) -> None:
    dk1_value = dk1_selection.value
    neighbour_value = neighbour_selection.value
    value = None if dk1_value is None or neighbour_value is None else float(neighbour_value) - float(dk1_value)
    derived = derive_from_inputs(
        series_id=name,
        definition_id=NEIGHBOUR_DEFINITION_ID,
        unit=PRICE_UNIT,
        delivery_time_utc=slot.delivery_time_utc,
        value=value,
        inputs=(dk1_selection, neighbour_selection),
        origin_at_utc=origin_at,
        vintage_id=f"{name}-{slot.delivery_time_utc.isoformat()}",
    )
    _write(row, name, derived)


def _write_negative(row: dict[str, object], name: str, selection: AsOfSelection) -> None:
    if selection.value is None:
        row[name] = None
        row[f"{name}_reason"] = selection.primary_reason.value
        return
    row[name] = 1.0 if float(selection.value) < 0 else 0.0
    row[f"{name}_reason"] = ReasonCode.SELECTED.value


def _write_cross_section(
    row: dict[str, object],
    dk1_selection: AsOfSelection,
    neighbour_values: dict[str, float | None],
) -> None:
    values: list[float | None] = [None if dk1_selection.value is None else float(dk1_selection.value)]
    values.extend(neighbour_values[zone] for zone in NEIGHBOUR_ZONES)
    if any(value is None or not math.isfinite(value) for value in values):
        for name in ("xs_mean_lag24h", "xs_std_lag24h", "xs_range_lag24h", "neg_count_lag24h"):
            row[name] = None
            row[f"{name}_reason"] = ReasonCode.MISSING_INPUT.value
        return
    numeric = [float(value) for value in values if value is not None]
    center = sum(numeric) / len(numeric)
    variance = sum((value - center) ** 2 for value in numeric) / len(numeric)
    row["xs_mean_lag24h"] = center
    row["xs_std_lag24h"] = math.sqrt(variance)
    row["xs_range_lag24h"] = max(numeric) - min(numeric)
    row["neg_count_lag24h"] = float(sum(1 for value in numeric if value < 0))
    for name in ("xs_mean_lag24h", "xs_std_lag24h", "xs_range_lag24h", "neg_count_lag24h"):
        row[f"{name}_reason"] = ReasonCode.SELECTED.value


def _attach_factor(frame: pd.DataFrame, factor: RegionalFactor) -> None:
    scores: list[float | None] = []
    reasons: list[str] = []
    columns = [AUDIT_DK1_LAG24, *(level_name(zone, "lag24h") for zone in NEIGHBOUR_ZONES)]
    for _, record in frame.iterrows():
        raw = [record[name] for name in columns]
        if any(_missing_cell(value) for value in raw):
            scores.append(None)
            reasons.append(ReasonCode.MISSING_INPUT.value)
            continue
        if factor.status != "fit":
            scores.append(None)
            reasons.append(ReasonCode.INSUFFICIENT_HISTORY.value)
            continue
        scores.append(factor.score([float(value) for value in raw]))
        reasons.append(ReasonCode.SELECTED.value)
    frame["regional_pc1_lag24h"] = scores
    frame["regional_pc1_lag24h_reason"] = reasons


def _read_written(row: dict[str, object], name: str) -> float | None:
    value = row.get(name)
    if value is None or _missing_cell(value):
        return None
    return float(value)  # type: ignore[arg-type]


def _missing_cell(value: object) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except TypeError:
        return False


def _target_label(book: PriceBook, delivery_time_utc: datetime) -> InformationRecord | None:
    vintages = book.vintages_at(delivery_time_utc)
    if len(vintages) != 1:
        return None
    return vintages[0]


def _zone_book(frame: pd.DataFrame, zone: str) -> ZoneBook:
    subset = frame.loc[frame["price_area"].astype(str) == zone]
    observations: list[tuple[datetime, InformationRecord]] = []
    for index, record in subset.iterrows():
        price = record["price_eur"]
        if _missing_cell(price) or not math.isfinite(float(price)):
            continue
        completeness = str(record["completeness"]) if "completeness" in subset.columns else "complete"
        if completeness != "complete":
            continue
        instant = as_utc(pd.Timestamp(record["delivery_time_utc"]).to_pydatetime())
        retrieved = None
        if "retrieved_at_utc" in subset.columns and not _missing_cell(record["retrieved_at_utc"]):
            retrieved = as_utc(pd.Timestamp(record["retrieved_at_utc"]).to_pydatetime())
        observations.append(
            (
                instant,
                InformationRecord(
                    series_id=_series_id(zone),
                    definition_id=NEIGHBOUR_DEFINITION_ID,
                    delivery_time_utc=instant,
                    value=float(price),
                    unit=PRICE_UNIT,
                    initialised_at_utc=None,
                    published_at_utc=None,
                    retrieved_at_utc=retrieved,
                    vintage_id=f"{zone}-{index}",
                    earliest_eligible_at_utc=_eligible(instant),
                    availability_track="reconstructed",
                    availability_evidence=NEIGHBOUR_EVIDENCE,
                ),
            )
        )
    return ZoneBook(zone, observations)


def _eligible(instant: datetime) -> datetime:
    from dk1_power.forecasting.prices import reconstructed_auction_available_at

    return reconstructed_auction_available_at(instant)


def _series_id(series: str) -> str:
    if series == "dk1":
        return PRICE_SERIES_ID
    return f"neighbour.{series}.price_hour_eur"


def _definition_id(series: str) -> str:
    if series == "dk1":
        return PRICE_DEFINITION_ID
    return NEIGHBOUR_DEFINITION_ID


def _empty_factor_frame() -> pd.DataFrame:
    columns = [AUDIT_DK1_LAG24, *(level_name(zone, "lag24h") for zone in NEIGHBOUR_ZONES)]
    frame = pd.DataFrame(columns=["delivery_local_date", *columns])
    return frame
