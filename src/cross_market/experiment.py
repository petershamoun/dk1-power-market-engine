"""Controlled comparison of nested information sets.

This module names the columns and the common hours. It does not fit a model.
LEAR, ridge, elastic net and gradient boosting stay with the forecasting work.
"""

from __future__ import annotations

import pandas as pd

from cross_market.catalog import INFORMATION_SETS, information_set_columns

COMPARISON_SET = "dk1_plus_regional_factors"
TARGET_COLUMN = "target_price_eur"


def model_frame(frame: pd.DataFrame, information_set: str) -> pd.DataFrame:
    """Cross-market columns for one set, without the target or provenance."""

    if information_set == "dk1_prices_calendar":
        raise ValueError(
            "DK1 price and calendar columns are dk1_power.forecasting.prices.MODEL_FEATURE_COLUMNS. "
            "Join them on origin_at_utc and delivery_time_utc. This package does not copy them."
        )
    columns = information_set_columns(information_set)
    if TARGET_COLUMN in columns:
        raise ValueError("the target is not a cross-market feature")
    missing = [name for name in columns if name not in frame.columns]
    if missing:
        raise ValueError(f"feature frame is missing {missing}")
    out = frame.loc[:, list(columns)].copy()
    if TARGET_COLUMN in out.columns:
        raise ValueError("target_price_eur leaked into the model frame")
    return out


def set_complete_mask(frame: pd.DataFrame, information_set: str) -> pd.Series:
    """Hours on which every column of this cross-market set and the target are finite."""

    if TARGET_COLUMN not in frame.columns:
        raise ValueError("feature frame has no target_price_eur")
    columns = information_set_columns(information_set)
    if not columns:
        return frame[TARGET_COLUMN].notna()
    return frame.loc[:, list(columns)].notna().all(axis=1) & frame[TARGET_COLUMN].notna()


def common_evaluation_mask(frame: pd.DataFrame) -> pd.Series:
    """One sample for every nested specification.

    The mask is the hours on which the largest set is complete. Smaller sets
    are compared on these same hours, not on the larger sample they could
    have used alone.
    """

    return set_complete_mask(frame, COMPARISON_SET)


def information_set_names() -> tuple[str, ...]:
    return tuple(INFORMATION_SETS)
