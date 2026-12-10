"""Ex-post cross-market description.

These tables use realised auction prices. They are not forecast features and
they are not causal estimates. A small absolute spread is not evidence of
unconstrained interconnector capacity.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from cross_market.catalog import EXTREME_PRICE_EUR, REPORTING_SPREAD_EUR, SPREAD_DEFINITION, TIGHT_SPREAD_EUR
from cross_market.panel import ex_post_panel, regular_utc_panel
from cross_market.topology import DK1_ZONE, ZONE_LINKS
from market_data.plan import NEIGHBOUR_ZONES

MIN_ASSOCIATION_PAIRS = 24
LEAD_LAG_HOURS = 24

# Pre-specified partitions. They are not estimated break dates.
# The two transition windows overlap calendar 2025. They are a contrast,
# not a second partition of the sample.
PRE_SPECIFIED_WINDOWS: tuple[tuple[str, date, date], ...] = (
    ("calendar_2020", date(2020, 1, 1), date(2021, 1, 1)),
    ("calendar_2021", date(2021, 1, 1), date(2022, 1, 1)),
    ("calendar_2022", date(2022, 1, 1), date(2023, 1, 1)),
    ("calendar_2023", date(2023, 1, 1), date(2024, 1, 1)),
    ("calendar_2024", date(2024, 1, 1), date(2025, 1, 1)),
    ("calendar_2025", date(2025, 1, 1), date(2026, 1, 1)),
    ("calendar_2026", date(2026, 1, 1), date(2027, 1, 1)),
    ("before_quarter_hour_auction", date(2025, 7, 3), date(2025, 10, 1)),
    ("after_quarter_hour_auction", date(2025, 10, 1), date(2025, 12, 30)),
)


def describe(dk1: pd.DataFrame, neighbours: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Build the descriptive tables. No number in these tables is invented upstream."""

    panel = ex_post_panel(dk1, neighbours)
    return {
        "coverage": _coverage(panel),
        "correlation_overall": _pairwise_correlation(panel, "overall"),
        "correlation_by_year": _grouped_correlation(panel, "year"),
        "correlation_by_season": _grouped_correlation(panel, "season"),
        "correlation_by_local_hour": _grouped_correlation(panel, "local_hour"),
        "correlation_by_window": _window_correlation(panel),
        "spreads": _spreads(panel),
        "negative_cooccurrence": _negative(panel),
        "extreme_cooccurrence": _extremes(panel),
        "lead_lag": _lead_lag(panel),
        "connection_status": _connections(),
    }


def _coverage(panel: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for zone in (DK1_ZONE, *NEIGHBOUR_ZONES):
        series = panel[zone] if zone in panel.columns else pd.Series(dtype=float)
        observed = int(series.notna().sum()) if len(series) else 0
        rows.append(
            {
                "price_area": zone,
                "rows_in_panel": int(len(panel)),
                "finite_prices": observed,
                "null_prices": int(len(panel) - observed),
                "analysis_track": "ex_post",
                "price_unit": "EUR/MWh",
            }
        )
    return pd.DataFrame(rows)


def _pairwise_correlation(panel: pd.DataFrame, scope: str, *, scope_value: object = "all") -> pd.DataFrame:
    return pd.DataFrame(_correlation_records(panel, scope, scope_value))


def _correlation_records(panel: pd.DataFrame, scope: str, scope_value: object) -> list[dict[str, object]]:
    rows = []
    zones = [DK1_ZONE, *NEIGHBOUR_ZONES]
    for left_index, left in enumerate(zones):
        for right in zones[left_index:]:
            pairs = _pairs(panel, left, right)
            rows.append(_corr_row(left, right, pairs, scope, scope_value))
    return rows


def _grouped_correlation(panel: pd.DataFrame, column: str) -> pd.DataFrame:
    records: list[dict[str, object]] = []
    if panel.empty:
        return _pairwise_correlation(panel, column)
    for value, subset in panel.groupby(column, sort=True):
        records.extend(_correlation_records(subset, column, value))
    return pd.DataFrame(records)


def _window_correlation(panel: pd.DataFrame) -> pd.DataFrame:
    records: list[dict[str, object]] = []
    for name, start, end in PRE_SPECIFIED_WINDOWS:
        if panel.empty:
            subset = panel
        else:
            dates = panel["local_date"]
            subset = panel.loc[(dates >= start) & (dates < end)]
        for record in _correlation_records(subset, "pre_specified_window", name):
            record["window_start"] = start.isoformat()
            record["window_end_exclusive"] = end.isoformat()
            records.append(record)
    return pd.DataFrame(records)


def _spreads(panel: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for zone in NEIGHBOUR_ZONES:
        pairs = _pairs(panel, DK1_ZONE, zone)
        if pairs.empty:
            spread = np.array([])
        else:
            spread = pairs[zone].to_numpy(dtype=float) - pairs[DK1_ZONE].to_numpy(dtype=float)
        rows.append(
            {
                "price_area": zone,
                "spread_definition": SPREAD_DEFINITION,
                "connection_status": ZONE_LINKS[zone].status,
                "pair_count": int(len(spread)),
                "mean_eur_mwh": _stat(spread, np.mean),
                "median_eur_mwh": _stat(spread, np.median),
                "mean_absolute_eur_mwh": _stat(np.abs(spread), np.mean) if len(spread) else None,
                "share_abs_at_most_1_eur": _share(spread, TIGHT_SPREAD_EUR),
                "share_abs_at_most_5_eur": _share(spread, REPORTING_SPREAD_EUR),
                "min_eur_mwh": _stat(spread, np.min),
                "max_eur_mwh": _stat(spread, np.max),
                "interpretation": "descriptive_price_gap_not_capacity",
            }
        )
    return pd.DataFrame(rows)


def _negative(panel: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for zone in NEIGHBOUR_ZONES:
        pairs = _pairs(panel, DK1_ZONE, zone)
        count = int(len(pairs))
        if count == 0:
            both = only_dk1 = only_zone = None
        else:
            dk1_neg = pairs[DK1_ZONE].to_numpy(dtype=float) < 0
            zone_neg = pairs[zone].to_numpy(dtype=float) < 0
            both = float(np.mean(dk1_neg & zone_neg))
            only_dk1 = float(np.mean(dk1_neg & ~zone_neg))
            only_zone = float(np.mean(~dk1_neg & zone_neg))
        rows.append(
            {
                "price_area": zone,
                "pair_count": count,
                "share_both_negative": both,
                "share_only_dk1_negative": only_dk1,
                "share_only_neighbour_negative": only_zone,
                "interpretation": "co_occurrence_not_contagion",
            }
        )
    return pd.DataFrame(rows)


def _extremes(panel: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for zone in NEIGHBOUR_ZONES:
        pairs = _pairs(panel, DK1_ZONE, zone)
        rows.append(_extreme_row(pairs, zone, source=DK1_ZONE, other=zone))
        rows.append(_extreme_row(pairs, zone, source=zone, other=DK1_ZONE))
    return pd.DataFrame(rows)


def _extreme_row(pairs: pd.DataFrame, zone: str, *, source: str, other: str) -> dict[str, object]:
    if pairs.empty:
        hot = pairs
    else:
        hot = pairs.loc[pairs[source] >= EXTREME_PRICE_EUR]
    count = int(len(hot))
    share = None
    if count >= MIN_ASSOCIATION_PAIRS:
        other_values = hot[other].to_numpy(dtype=float)
        share = float(np.mean(other_values >= EXTREME_PRICE_EUR))
    return {
        "price_area": zone,
        "condition_zone": source,
        "other_zone": other,
        "threshold_eur_mwh": EXTREME_PRICE_EUR,
        "condition_count": count,
        "share_other_also_extreme": share,
        "mean_other_eur_mwh": None if count == 0 else float(hot[other].mean()),
        "interpretation": "descriptive_co_occurrence_not_transmission",
        "withheld_reason": None if count >= MIN_ASSOCIATION_PAIRS else "fewer_than_24_conditioning_hours",
    }


def _lead_lag(panel: pd.DataFrame) -> pd.DataFrame:
    regular = regular_utc_panel(panel)
    rows = []
    if regular.empty or DK1_ZONE not in regular.columns:
        return pd.DataFrame(rows)
    dk1 = regular[DK1_ZONE]
    for zone in NEIGHBOUR_ZONES:
        series = regular[zone]
        best_lag = None
        best_abs = -1.0
        zone_rows = []
        for lag in range(-LEAD_LAG_HOURS, LEAD_LAG_HOURS + 1):
            paired = pd.concat([dk1, series.shift(-lag)], axis=1, keys=("dk1", "zone")).dropna()
            count = int(len(paired))
            correlation = _safe_corr(paired["dk1"], paired["zone"]) if count >= MIN_ASSOCIATION_PAIRS else None
            if correlation is not None and abs(correlation) > best_abs:
                best_abs = abs(correlation)
                best_lag = lag
            zone_rows.append(
                {
                    "price_area": zone,
                    "lag_hours": lag,
                    "pair_count": count,
                    "correlation": correlation,
                    "definition": "corr(DK1(t), zone(t+lag_hours))",
                    "interpretation": "descriptive_association_not_a_causal_lead",
                }
            )
        for item in zone_rows:
            item["association_peak_lag_hours"] = best_lag
        rows.extend(zone_rows)
    return pd.DataFrame(rows)


def _connections() -> pd.DataFrame:
    rows = []
    for zone in NEIGHBOUR_ZONES:
        link = ZONE_LINKS[zone]
        rows.append({"price_area": zone, "connection_status": link.status, "evidence": link.evidence})
    return pd.DataFrame(rows)


def _pairs(panel: pd.DataFrame, left: str, right: str) -> pd.DataFrame:
    if panel.empty or left not in panel.columns or right not in panel.columns:
        return pd.DataFrame(columns=[left, right])
    return panel.loc[:, [left, right]].dropna()


def _corr_row(left: str, right: str, pairs: pd.DataFrame, scope: str, scope_value: object) -> dict[str, object]:
    count = int(len(pairs))
    if left == right:
        correlation: float | None = 1.0 if count >= MIN_ASSOCIATION_PAIRS else None
    else:
        correlation = _safe_corr(pairs[left], pairs[right]) if count >= MIN_ASSOCIATION_PAIRS else None
    return {
        "left_zone": left,
        "right_zone": right,
        "scope": scope,
        "scope_value": scope_value,
        "pair_count": count,
        "correlation": correlation,
        "analysis_track": "ex_post",
        "withheld_reason": None if count >= MIN_ASSOCIATION_PAIRS else "fewer_than_24_pairwise_hours",
    }


def _safe_corr(left: pd.Series, right: pd.Series) -> float | None:
    if left.nunique(dropna=True) < 2 or right.nunique(dropna=True) < 2:
        return None
    value = float(left.corr(right))
    if not np.isfinite(value):
        return None
    return value


def _stat(values: np.ndarray, function: object) -> float | None:
    if len(values) == 0:
        return None
    result = function(values)
    if not np.isfinite(result):
        return None
    return float(result)


def _share(spread: np.ndarray, band: float) -> float | None:
    if len(spread) < MIN_ASSOCIATION_PAIRS:
        return None
    return float(np.mean(np.abs(spread) <= band))
