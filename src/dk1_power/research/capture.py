"""Generation-weighted capture prices for offshore wind, onshore wind and solar.

The reference price uses the same eligible timestamps as the capture price.
A zero generation volume stays in that set and does not change the weighted
sums. Negative generation is excluded and reported. It is not clipped to zero.
A capture rate is withheld when the reference price is near zero or negative.
The capture spread is still reported. After the quarter-hour transition, an
hourly price is a time average, so hourly generation times that price is an
hourly market-value proxy rather than quarter-hour revenue.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from dk1_power.research.definitions import NEAR_ZERO_REFERENCE_EUR


@dataclass(frozen=True)
class CaptureResult:
    """One capture calculation and the volumes it refused."""

    status: str
    eligible_hours: int
    zero_generation_hours: int
    excluded_null_hours: int
    excluded_negative_hours: int
    excluded_negative_mwh: float
    generation_mwh: float | None
    capture_price_eur_mwh: float | None
    reference_price_eur_mwh: float | None
    capture_spread_eur_mwh: float | None
    capture_rate: float | None
    capture_rate_meaningful: bool
    negative_price_generation_mwh: float
    negative_price_generation_share: float | None


def capture_metrics(
    price: pd.Series | np.ndarray,
    generation: pd.Series | np.ndarray,
    *,
    near_zero_eur: float = NEAR_ZERO_REFERENCE_EUR,
) -> CaptureResult:
    """Capture price, rate and spread on one aligned pair of series.

    Position ``i`` of ``price`` and ``generation`` is the same delivery hour.
    Eligible hours have a finite price and finite generation at or above zero.
    """

    prices = np.asarray(pd.to_numeric(pd.Series(price), errors="coerce"), dtype=np.float64)
    volumes = np.asarray(pd.to_numeric(pd.Series(generation), errors="coerce"), dtype=np.float64)
    if prices.shape != volumes.shape:
        raise ValueError("price and generation must have the same length")
    if near_zero_eur < 0:
        raise ValueError("near_zero_eur must be non-negative")
    null = ~np.isfinite(prices) | ~np.isfinite(volumes)
    negative = np.isfinite(volumes) & (volumes < 0.0) & np.isfinite(prices)
    eligible = np.isfinite(prices) & np.isfinite(volumes) & (volumes >= 0.0)
    excluded_negative_mwh = float(volumes[negative].sum()) if negative.any() else 0.0
    zero_hours = int(np.sum(eligible & (volumes == 0.0)))
    if not eligible.any():
        return _empty(
            status="no_eligible_hours",
            null_hours=int(null.sum()),
            negative_hours=int(negative.sum()),
            excluded_negative_mwh=excluded_negative_mwh,
            zero_hours=0,
        )
    used_price = prices[eligible]
    used_volume = volumes[eligible]
    denominator = float(used_volume.sum())
    negative_generation = float(used_volume[used_price < 0.0].sum())
    if denominator <= 0.0 or not np.isfinite(denominator):
        return _empty(
            status="zero_or_invalid_denominator",
            null_hours=int(null.sum()),
            negative_hours=int(negative.sum()),
            excluded_negative_mwh=excluded_negative_mwh,
            zero_hours=zero_hours,
            eligible_hours=int(eligible.sum()),
        )
    capture_price = float(np.sum(used_price * used_volume) / denominator)
    reference = float(np.mean(used_price))
    meaningful = bool(reference > near_zero_eur)
    share = negative_generation / denominator
    return CaptureResult(
        status="defined",
        eligible_hours=int(eligible.sum()),
        zero_generation_hours=zero_hours,
        excluded_null_hours=int(null.sum()),
        excluded_negative_hours=int(negative.sum()),
        excluded_negative_mwh=excluded_negative_mwh,
        generation_mwh=denominator,
        capture_price_eur_mwh=capture_price,
        reference_price_eur_mwh=reference,
        capture_spread_eur_mwh=capture_price - reference,
        capture_rate=None if not meaningful else capture_price / reference,
        capture_rate_meaningful=meaningful,
        negative_price_generation_mwh=negative_generation,
        negative_price_generation_share=share,
    )


def capture_frame(
    frame: pd.DataFrame,
    *,
    technology: str,
    generation_column: str,
    group_columns: tuple[str, ...] = (),
) -> pd.DataFrame:
    """Capture metrics for a technology, optionally inside groups.

    Groups with no rows are omitted. The result is not annualised.
    """

    if frame.empty or generation_column not in frame or "price_eur" not in frame:
        return pd.DataFrame()
    groups: list[tuple[tuple[object, ...], pd.DataFrame]]
    if group_columns:
        groups = list(frame.groupby(list(group_columns), sort=True, dropna=False))
    else:
        groups = [((), frame)]
    rows: list[dict[str, object]] = []
    for key, group in groups:
        result = capture_metrics(group["price_eur"], group[generation_column])
        row: dict[str, object] = {
            "technology": technology,
            "generation_column": generation_column,
            "price_resolution_note": (
                "Where the hourly price is a mean of quarter-hour prices, "
                "capture price is an hourly market-value proxy, not quarter-hour revenue."
            ),
            **_as_row(result),
        }
        keys = key if isinstance(key, tuple) else (key,)
        for name, value in zip(group_columns, keys, strict=True):
            row[name] = value
        rows.append(row)
    return pd.DataFrame(rows)


def _as_row(result: CaptureResult) -> dict[str, object]:
    return {
        "status": result.status,
        "eligible_hours": result.eligible_hours,
        "zero_generation_hours": result.zero_generation_hours,
        "excluded_null_hours": result.excluded_null_hours,
        "excluded_negative_hours": result.excluded_negative_hours,
        "excluded_negative_mwh": result.excluded_negative_mwh,
        "generation_mwh": result.generation_mwh,
        "capture_price_eur_mwh": result.capture_price_eur_mwh,
        "reference_price_eur_mwh": result.reference_price_eur_mwh,
        "capture_spread_eur_mwh": result.capture_spread_eur_mwh,
        "capture_rate": result.capture_rate,
        "capture_rate_meaningful": result.capture_rate_meaningful,
        "negative_price_generation_mwh": result.negative_price_generation_mwh,
        "negative_price_generation_share": result.negative_price_generation_share,
    }


def _empty(
    *,
    status: str,
    null_hours: int,
    negative_hours: int,
    excluded_negative_mwh: float,
    zero_hours: int,
    eligible_hours: int = 0,
) -> CaptureResult:
    return CaptureResult(
        status=status,
        eligible_hours=eligible_hours,
        zero_generation_hours=zero_hours,
        excluded_null_hours=null_hours,
        excluded_negative_hours=negative_hours,
        excluded_negative_mwh=excluded_negative_mwh,
        generation_mwh=None,
        capture_price_eur_mwh=None,
        reference_price_eur_mwh=None,
        capture_spread_eur_mwh=None,
        capture_rate=None,
        capture_rate_meaningful=False,
        negative_price_generation_mwh=0.0,
        negative_price_generation_share=None,
    )
