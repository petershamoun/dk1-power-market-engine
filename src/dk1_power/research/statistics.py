"""Descriptive statistics that do not assume independent hours.

Correlations are Pearson correlations on pairs separated by an exact number
of UTC hours. No p-values are returned. A gap or a missing price ends a run
of negative prices. Nulls are dropped rather than filled.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd

from dk1_power.research.definitions import (
    BIN_WIDTH_MWH,
    HIGH_PRICE_EUR,
    MIN_BIN_COUNT,
    bin_left_edge,
    is_exact_zero_price,
    is_high_price,
    is_negative_price,
)

HOUR_NS = 3_600_000_000_000


def _pair_exact_hours(series: pd.Series, lag_hours: int) -> pd.DataFrame:
    """Inner-join a series to itself where the timestamps differ by exact UTC hours."""

    now = series.rename("now").reset_index()
    now.columns = ["hour_utc", "now"]
    now["key"] = now["hour_utc"].astype("int64") - lag_hours * HOUR_NS
    past = series.rename("past").reset_index()
    past.columns = ["hour_utc", "past"]
    past["key"] = past["hour_utc"].astype("int64")
    return now.merge(past[["key", "past"]], on="key", how="inner")


def finite_array(values: np.ndarray | pd.Series) -> np.ndarray:
    array = np.asarray(values, dtype=np.float64)
    return array[np.isfinite(array)]


def quantile_map(values: np.ndarray, probabilities: tuple[float, ...]) -> dict[str, float] | None:
    sample = finite_array(values)
    if sample.size == 0:
        return None
    estimates = np.quantile(sample, probabilities, method="linear")
    return {
        f"p{int(round(probability * 100)):02d}": float(estimate)
        for probability, estimate in zip(probabilities, estimates, strict=True)
    }


def standardised_skewness(values: np.ndarray) -> float | None:
    """Third standardised moment with divisor n.

    This describes shape. It is not a test and it has no standard error.
    """

    sample = finite_array(values)
    if sample.size < 3:
        return None
    centered = sample - float(np.mean(sample))
    second = float(np.mean(centered**2))
    if second <= 0.0:
        return 0.0
    third = float(np.mean(centered**3))
    return third / (second**1.5)


def price_shape(values: np.ndarray, *, high_threshold: float = 150.0) -> dict[str, float | int | None]:
    """Describe a price sample. Negative and zero prices stay in the sample."""

    sample = finite_array(values)
    quantiles = quantile_map(sample, (0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99))
    if sample.size == 0 or quantiles is None:
        return {"n": 0}
    negative = int(np.sum(sample < 0.0))
    zeros = int(np.sum(np.abs(sample) <= 1e-9))
    high = int(np.sum(sample >= high_threshold))
    return {
        "n": int(sample.size),
        "mean": float(np.mean(sample)),
        "median": quantiles["p50"],
        "std": float(np.std(sample, ddof=0)),
        "minimum": float(np.min(sample)),
        "maximum": float(np.max(sample)),
        "skewness": standardised_skewness(sample),
        "share_negative": negative / sample.size,
        "share_zero": zeros / sample.size,
        "share_high": high / sample.size,
        "n_negative": negative,
        "n_zero": zeros,
        "n_high": high,
        **quantiles,
    }


def _indexed(hour_utc: pd.Series, values: pd.Series) -> pd.Series:
    frame = pd.DataFrame(
        {
            "hour_utc": pd.to_datetime(hour_utc, utc=True),
            "value": pd.to_numeric(values, errors="coerce"),
        }
    )
    frame = frame.dropna(subset=["value"]).drop_duplicates("hour_utc", keep="first")
    series = frame.set_index("hour_utc")["value"].sort_index()
    series.index = pd.DatetimeIndex(series.index).tz_convert("UTC")
    return series


def correlation_at_exact_lags(
    hour_utc: pd.Series,
    values: pd.Series,
    lags: tuple[int, ...],
) -> list[dict[str, float | int | None]]:
    """Pearson correlation of a series with itself at exact UTC hour lags.

    Pairs exist only when both timestamps are present and exactly ``lag`` hours
    apart. A missing hour is not bridged by shifting positions.
    """

    series = _indexed(hour_utc, values)
    rows: list[dict[str, float | int | None]] = []
    for lag in lags:
        if lag <= 0:
            raise ValueError("lags must be positive hour counts")
        joined = _pair_exact_hours(series, lag)
        correlation: float | None
        if len(joined) < 3 or float(joined["now"].std(ddof=0)) == 0.0 or float(joined["past"].std(ddof=0)) == 0.0:
            correlation = None
        else:
            correlation = float(joined["now"].corr(joined["past"]))
        absolute = (joined["now"] - joined["past"]).abs() if len(joined) else pd.Series(dtype=float)
        rows.append(
            {
                "lag_hours": lag,
                "n_pairs": int(len(joined)),
                "correlation": correlation,
                "mean_absolute_difference": None if absolute.empty else float(absolute.mean()),
            }
        )
    return rows


def exact_hour_changes(hour_utc: pd.Series, values: pd.Series) -> np.ndarray:
    """First differences across pairs of observations exactly one UTC hour apart."""

    series = _indexed(hour_utc, values)
    joined = _pair_exact_hours(series, 1).rename(columns={"past": "previous"})
    if joined.empty:
        return np.asarray([], dtype=np.float64)
    return (joined["now"] - joined["previous"]).to_numpy(dtype=np.float64)


def change_summary(changes: np.ndarray) -> dict[str, float | int | None]:
    sample = finite_array(changes)
    quantiles = quantile_map(sample, (0.01, 0.10, 0.50, 0.90, 0.99))
    if quantiles is None:
        return {"n": 0}
    return {"n": int(sample.size), "mean": float(np.mean(sample)), **quantiles}


def pairwise_correlation(left: pd.Series, right: pd.Series) -> dict[str, float | int | None]:
    frame = pd.concat([left.rename("left"), right.rename("right")], axis=1)
    frame = frame.apply(pd.to_numeric, errors="coerce").dropna()
    if len(frame) < 3 or float(frame["left"].std(ddof=0)) == 0.0 or float(frame["right"].std(ddof=0)) == 0.0:
        return {"n": int(len(frame)), "correlation": None}
    return {"n": int(len(frame)), "correlation": float(frame["left"].corr(frame["right"]))}


def negative_price_episodes(
    hour_utc: pd.Series,
    prices: pd.Series,
    *,
    step: timedelta | None = None,
) -> list[int]:
    """Durations of runs with price strictly below zero.

    The next observation continues a run only when its UTC timestamp is exactly
    one step later. The default step is one hour. A missing timestamp, a null
    price, a zero price, or a positive price ends the run. Duration counts
    delivery intervals, which equal hours when the step is one hour.
    """

    interval = step if step is not None else timedelta(hours=1)
    step_ns = int(interval.total_seconds() * 1_000_000_000)
    frame = pd.DataFrame(
        {
            "hour_utc": pd.to_datetime(hour_utc, utc=True),
            "price": pd.to_numeric(prices, errors="coerce"),
        }
    )
    frame = frame.drop_duplicates("hour_utc", keep="first").sort_values("hour_utc")
    episodes: list[int] = []
    run = 0
    previous_ns: int | None = None
    for instant, price in zip(frame["hour_utc"], frame["price"], strict=True):
        timestamp = pd.Timestamp(instant)
        stamp_ns = int(timestamp.value)
        negative = bool(pd.notna(price) and float(price) < 0.0)
        continues = previous_ns is not None and stamp_ns - previous_ns == step_ns
        if negative and continues:
            run += 1
        elif negative:
            if run:
                episodes.append(run)
            run = 1
        else:
            if run:
                episodes.append(run)
            run = 0
        if pd.notna(price):
            previous_ns = stamp_ns
        else:
            previous_ns = None
            if run:
                episodes.append(run)
            run = 0
    if run:
        episodes.append(run)
    return episodes


def episode_summary(durations: list[int]) -> dict[str, float | int | None]:
    if not durations:
        return {"n_episodes": 0, "hours": 0, "mean_hours": None, "max_hours": None, "share_multi_hour": None}
    array = np.asarray(durations, dtype=np.float64)
    return {
        "n_episodes": int(array.size),
        "hours": int(array.sum()),
        "mean_hours": float(array.mean()),
        "max_hours": int(array.max()),
        "share_multi_hour": float(np.mean(array >= 2)),
    }


def binned_conditional_prices(
    residual: pd.Series,
    price: pd.Series,
    *,
    width: float = BIN_WIDTH_MWH,
    min_count: int = MIN_BIN_COUNT,
) -> pd.DataFrame:
    """Empirical price quantiles inside pre-specified residual-load bins.

    Hours with a null residual or a null price are omitted. They are not placed
    in a zero bin. Bins below ``min_count`` keep their counts and leave the
    quantile columns null so a thin tail is not drawn as a curve.
    """

    frame = pd.DataFrame(
        {"residual_mwh": pd.to_numeric(residual, errors="coerce"), "price_eur": pd.to_numeric(price, errors="coerce")}
    )
    frame = frame.dropna()
    if frame.empty:
        return pd.DataFrame(
            columns=[
                "bin_left_mwh",
                "bin_right_mwh",
                "n",
                "report_quantiles",
                "p10",
                "p50",
                "p90",
                "dispersion_p90_p10",
                "share_negative",
                "share_high",
            ]
        )
    frame["bin_left_mwh"] = frame["residual_mwh"].map(lambda value: bin_left_edge(float(value), width))
    rows: list[dict[str, float | int | bool]] = []
    for left, group in frame.groupby("bin_left_mwh", sort=True):
        prices = group["price_eur"].to_numpy(dtype=np.float64)
        count = int(prices.size)
        report = count >= min_count
        quantiles = quantile_map(prices, (0.10, 0.50, 0.90)) if report else None
        rows.append(
            {
                "bin_left_mwh": float(left),
                "bin_right_mwh": float(left) + width,
                "n": count,
                "report_quantiles": report,
                "p10": None if quantiles is None else quantiles["p10"],
                "p50": None if quantiles is None else quantiles["p50"],
                "p90": None if quantiles is None else quantiles["p90"],
                "dispersion_p90_p10": (None if quantiles is None else quantiles["p90"] - quantiles["p10"]),
                "share_negative": float(np.mean(prices < 0.0)),
                "share_high": float(np.mean(prices >= HIGH_PRICE_EUR)),
            }
        )
    return pd.DataFrame(rows)


def within_hour_quarter_spans(instants: list[datetime], prices: list[float | None]) -> pd.DataFrame:
    """Range and time average of native quarter-hour prices inside each UTC hour.

    An hour is complete only when minutes 00, 15, 30 and 45 each occur once and
    each price is finite. Duplicate or misaligned quarters make the hour
    incomplete. The average is arithmetic. It is not volume-weighted.
    """

    expected_minutes = {0, 15, 30, 45}
    grouped: dict[datetime, dict[int, list[float | None]]] = {}
    for instant, price in zip(instants, prices, strict=True):
        if instant.tzinfo is None:
            raise ValueError("quarter timestamps must be timezone-aware UTC")
        aligned = instant.astimezone(UTC)
        if aligned.second != 0 or aligned.microsecond != 0:
            continue
        hour = aligned.replace(minute=0)
        grouped.setdefault(hour, {}).setdefault(aligned.minute, []).append(price)
    rows: list[dict[str, object]] = []
    for hour in sorted(grouped):
        minutes = grouped[hour]
        flags: list[str] = []
        if set(minutes) != expected_minutes:
            flags.append("missing_or_misaligned_quarter")
        if any(len(values) != 1 for values in minutes.values()):
            flags.append("duplicate_quarter")
        values = [
            minutes[minute][0] for minute in sorted(expected_minutes) if minute in minutes and len(minutes[minute]) == 1
        ]
        if any(value is None or not math.isfinite(float(value)) for value in values):
            flags.append("null_quarter_price")
        complete = not flags and len(values) == 4
        if complete:
            array = np.asarray([float(value) for value in values], dtype=np.float64)
            rows.append(
                {
                    "hour_utc": hour,
                    "complete": True,
                    "quarter_count": 4,
                    "mean_eur_mwh": float(np.mean(array)),
                    "minimum_eur_mwh": float(np.min(array)),
                    "maximum_eur_mwh": float(np.max(array)),
                    "range_eur_mwh": float(np.max(array) - np.min(array)),
                }
            )
        else:
            rows.append(
                {
                    "hour_utc": hour,
                    "complete": False,
                    "quarter_count": len(minutes),
                    "mean_eur_mwh": None,
                    "minimum_eur_mwh": None,
                    "maximum_eur_mwh": None,
                    "range_eur_mwh": None,
                }
            )
    return pd.DataFrame(rows)


def price_duration_curve(prices: pd.Series) -> pd.DataFrame:
    """Prices sorted from highest to lowest, with the empirical duration share.

    Missing prices are omitted. The horizontal axis is the share of observed
    delivery intervals, so a gap is not drawn as a low price.
    """

    sample = finite_array(pd.to_numeric(prices, errors="coerce"))
    if sample.size == 0:
        return pd.DataFrame(columns=["duration_share", "price_eur_mwh"])
    ordered = np.sort(sample)[::-1]
    share = (np.arange(1, ordered.size + 1, dtype=np.float64)) / ordered.size
    return pd.DataFrame({"duration_share": share, "price_eur_mwh": ordered})


def remove_calendar_means(frame: pd.DataFrame, column: str) -> pd.Series:
    """Subtract the observed mean by local month and local hour.

    Nulls stay null. The means are a descriptive calendar pattern, not a
    fitted seasonal model and not a forecast.
    """

    if frame.empty or column not in frame:
        return pd.Series(dtype=float)
    work = frame.loc[:, ["local_month", "local_hour", column]].copy()
    means = work.groupby(["local_month", "local_hour"], sort=False)[column].transform("mean")
    return work[column] - means


def price_flags(price: float) -> dict[str, bool]:
    return {
        "negative": is_negative_price(price),
        "zero": is_exact_zero_price(price),
        "high": is_high_price(price),
    }
