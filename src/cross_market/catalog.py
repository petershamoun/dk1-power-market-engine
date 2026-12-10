"""Stable feature names, units and nested information sets.

DK1 price lags and calendar terms stay in the forecasting package. The sets
here are the columns this package adds. They are nested: each larger set
contains the previous cross-market columns.
"""

from __future__ import annotations

from dataclasses import dataclass

from market_data.plan import NEIGHBOUR_ZONES

FEATURE_SET_ID = "cross_market_v1"
UTC_LAGS: tuple[int, ...] = (24, 48, 168)
CLOCK_LAGS: tuple[tuple[str, int], ...] = (("prev_day", 1), ("prev_week", 7))
SPREAD_DEFINITION = "neighbour_price_eur_minus_dk1_price_eur"
TIGHT_SPREAD_EUR = 1.0
REPORTING_SPREAD_EUR = 5.0
# The Phase 2A high-price reporting threshold. It is not re-estimated here.
EXTREME_PRICE_EUR = 150.0


@dataclass(frozen=True)
class FeatureSpec:
    """One column a later model may read."""

    name: str
    unit: str
    family: str
    description: str
    zones: tuple[str, ...]
    lag_label: str
    requires_training_fit: bool = False


def lag_label(hours: int) -> str:
    return f"lag{hours}h"


def level_name(zone: str, label: str) -> str:
    return f"nb_{zone}_{label}"


def spread_name(zone: str, label: str) -> str:
    return f"spread_{zone}_minus_dk1_{label}"


def negative_name(zone: str) -> str:
    return f"neg_{zone}_lag24h"


def _labels() -> tuple[str, ...]:
    return tuple(lag_label(hours) for hours in UTC_LAGS) + tuple(label for label, _days in CLOCK_LAGS)


LEVEL_FEATURES: tuple[FeatureSpec, ...] = tuple(
    FeatureSpec(
        name=level_name(zone, label),
        unit="EUR/MWh",
        family="neighbour_price_level",
        description=f"Eligible {zone} day-ahead price at {label}, EUR/MWh.",
        zones=(zone,),
        lag_label=label,
    )
    for zone in NEIGHBOUR_ZONES
    for label in _labels()
)

SPREAD_FEATURES: tuple[FeatureSpec, ...] = tuple(
    FeatureSpec(
        name=spread_name(zone, label),
        unit="EUR/MWh",
        family="historical_spread",
        description=(
            f"{zone} minus DK1 at {label}, EUR/MWh. Positive means the neighbour auction was more expensive. "
            "This is not a congestion rent."
        ),
        zones=("DK1", zone),
        lag_label=label,
    )
    for zone in NEIGHBOUR_ZONES
    for label in _labels()
)

DISPERSION_FEATURES: tuple[FeatureSpec, ...] = (
    FeatureSpec(
        name="xs_mean_lag24h",
        unit="EUR/MWh",
        family="cross_section",
        description="Mean of DK1 and the five neighbour prices at the 24-hour UTC lag. Missing if any zone is missing.",
        zones=("DK1", *NEIGHBOUR_ZONES),
        lag_label="lag24h",
    ),
    FeatureSpec(
        name="xs_std_lag24h",
        unit="EUR/MWh",
        family="cross_section",
        description="Population standard deviation of those six prices. Missing if any zone is missing.",
        zones=("DK1", *NEIGHBOUR_ZONES),
        lag_label="lag24h",
    ),
    FeatureSpec(
        name="xs_range_lag24h",
        unit="EUR/MWh",
        family="cross_section",
        description="Maximum minus minimum of those six prices. Missing if any zone is missing.",
        zones=("DK1", *NEIGHBOUR_ZONES),
        lag_label="lag24h",
    ),
)

FACTOR_FEATURES: tuple[FeatureSpec, ...] = (
    FeatureSpec(
        name="regional_pc1_lag24h",
        unit="training_standardized_score",
        family="regional_factor",
        description=(
            "First principal component of the six lag-24 prices after training-sample standardisation. "
            "Loadings are fit on 2020–2023 delivery dates only. The DK1 loading is kept non-negative."
        ),
        zones=("DK1", *NEIGHBOUR_ZONES),
        lag_label="lag24h",
        requires_training_fit=True,
    ),
)

NEGATIVE_FEATURES: tuple[FeatureSpec, ...] = tuple(
    FeatureSpec(
        name=negative_name(zone),
        unit="indicator",
        family="negative_price",
        description=f"1 when the eligible lag-24 {zone} price is negative, else 0. Missing when that price is missing.",
        zones=(zone,),
        lag_label="lag24h",
    )
    for zone in ("DK1", *NEIGHBOUR_ZONES)
) + (
    FeatureSpec(
        name="neg_count_lag24h",
        unit="count",
        family="negative_price",
        description="How many of the six lag-24 prices are negative. Missing when any of the six is missing.",
        zones=("DK1", *NEIGHBOUR_ZONES),
        lag_label="lag24h",
    ),
)

FEATURE_CATALOG: tuple[FeatureSpec, ...] = (
    LEVEL_FEATURES + SPREAD_FEATURES + DISPERSION_FEATURES + FACTOR_FEATURES + NEGATIVE_FEATURES
)

_BY_NAME = {spec.name: spec for spec in FEATURE_CATALOG}


def feature_spec(name: str) -> FeatureSpec:
    try:
        return _BY_NAME[name]
    except KeyError as exc:
        raise ValueError(f"unknown cross-market feature {name}") from exc


INFORMATION_SETS: dict[str, tuple[str, ...]] = {
    "dk1_prices_calendar": (),
    "dk1_plus_neighbour_prices": tuple(spec.name for spec in LEVEL_FEATURES),
    "dk1_plus_neighbour_prices_and_spreads": tuple(spec.name for spec in (*LEVEL_FEATURES, *SPREAD_FEATURES)),
    "dk1_plus_regional_factors": tuple(spec.name for spec in FEATURE_CATALOG),
}


def information_set_columns(name: str) -> tuple[str, ...]:
    """Cross-market columns added by this information set. The first set adds none."""

    try:
        return INFORMATION_SETS[name]
    except KeyError as exc:
        known = ", ".join(INFORMATION_SETS)
        raise ValueError(f"unknown information set {name}. Known sets: {known}") from exc
