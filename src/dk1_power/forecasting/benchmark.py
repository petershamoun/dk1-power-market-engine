"""Run the initial DK1 price-history benchmark and write a local report.

The historical warehouse is read only. Nothing is downloaded. Synthetic or
fixture runs are marked so their scores are not read as DK1 findings.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from dk1_power.data.timestamps import wall_time_in_copenhagen
from dk1_power.forecasting.evaluate import coverage_summary, point_metrics, score_predictions
from dk1_power.forecasting.harness import walk_forward
from dk1_power.forecasting.models import (
    MODEL_VERSION,
    RIDGE_ALPHA_GRID,
    EmpiricalCalendarQuantiles,
    PersistenceWithErrorQuantiles,
    RidgeAutoregression,
)
from dk1_power.forecasting.origin import GATE_RULE_ID, ORIGIN_RULE_ID
from dk1_power.forecasting.periods import (
    PERIOD_ROLE,
    PSEUDO_OOS_START,
    SELECTION_START,
    period_name,
)
from dk1_power.forecasting.prices import (
    MODEL_FEATURE_COLUMNS,
    PUBLICATION_EVIDENCE,
    PUBLICATION_RULE_ID,
    PriceBook,
    build_feature_frame,
)

PREDICTION_COLUMNS = (
    "model_id",
    "model_version",
    "produces_distribution",
    "origin_at_utc",
    "gate_closure_at_utc",
    "delivery_time_utc",
    "delivery_local_date",
    "horizon_hours",
    "season",
    "local_year",
    "market_resolution",
    "period",
    "target_price_eur",
    "point",
    "q10",
    "q50",
    "q90",
    "training_label_count",
    "training_label_latest_delivery_utc",
    "refit_origin_at_utc",
    "feature_names",
)


def selection_history(frame: pd.DataFrame, selection_end: date) -> pd.DataFrame:
    """Drop delivery dates on or after ``selection_end`` before penalty selection."""

    if frame.empty:
        return frame
    local_dates = pd.to_datetime(frame["delivery_local_date"]).dt.date
    return frame.loc[local_dates < selection_end].copy()


def select_ridge_alpha(
    frame: pd.DataFrame,
    *,
    alphas: tuple[float, ...] = RIDGE_ALPHA_GRID,
    selection_start: date = SELECTION_START,
    selection_end: date = PSEUDO_OOS_START,
    window: str = "expanding",
    rolling_days: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, object]:
    """Choose the ridge penalty on the selection window only."""

    history = selection_history(frame, selection_end)
    grid: list[dict[str, object]] = []
    for alpha in alphas:
        if progress is not None:
            progress(f"selection: P2 ridge alpha {alpha:g}")
        predictions = walk_forward(
            history,
            lambda alpha=alpha: RidgeAutoregression(alpha),
            window=window,
            rolling_days=rolling_days,
        )
        if predictions.empty:
            grid.append({"alpha": alpha, "n": 0, "mae": None})
            continue
        local_dates = pd.to_datetime(predictions["delivery_local_date"]).dt.date
        scored = predictions.loc[(local_dates >= selection_start) & (local_dates < selection_end)]
        metrics = (
            point_metrics(scored["target_price_eur"], scored["point"]) if not scored.empty else {"n": 0, "mae": None}
        )
        grid.append({"alpha": alpha, "n": metrics["n"], "mae": metrics["mae"]})
    eligible = [row for row in grid if row["mae"] is not None]
    if not eligible:
        raise ValueError(
            "Ridge penalty selection has no finite forecasts in "
            f"{selection_start.isoformat()} through {selection_end.isoformat()}."
        )
    chosen = min(eligible, key=lambda row: (float(row["mae"]), float(row["alpha"])))
    return {
        "chosen_alpha": chosen["alpha"],
        "selection_start": selection_start.isoformat(),
        "selection_end_exclusive": selection_end.isoformat(),
        "grid": grid,
        "frozen_before_pseudo_out_of_sample": selection_end <= PSEUDO_OOS_START,
    }


def run_price_history_benchmark(
    prices: pd.DataFrame,
    output_dir: Path,
    *,
    window: str = "expanding",
    rolling_days: int | None = None,
    empirical_dk1_results: bool = False,
    selection_start: date = SELECTION_START,
    selection_end: date = PSEUDO_OOS_START,
    delivery_start: date | None = None,
    delivery_end: date | None = None,
    alphas: tuple[float, ...] = RIDGE_ALPHA_GRID,
) -> dict[str, object]:
    """Fit P0, P1 and P2 and write predictions, selection, and scores."""

    book = PriceBook.from_frame(prices)
    dates = _delivery_dates(prices, delivery_start=delivery_start, delivery_end=delivery_end)
    features = build_feature_frame(book, dates)
    if features.empty:
        raise ValueError("no delivery dates were available for the benchmark")
    selection = select_ridge_alpha(
        features,
        alphas=alphas,
        selection_start=selection_start,
        selection_end=selection_end,
        window=window,
        rolling_days=rolling_days,
    )
    alpha = float(selection["chosen_alpha"])
    builders = (
        ("P0", EmpiricalCalendarQuantiles),
        ("P1", PersistenceWithErrorQuantiles),
        ("P2", lambda: RidgeAutoregression(alpha)),
    )
    pieces = [walk_forward(features, factory, window=window, rolling_days=rolling_days) for _, factory in builders]
    predictions = pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame()
    model_ids = ("P0", "P1", "P2")
    scores = score_predictions(predictions, model_ids=model_ids) if not predictions.empty else pd.DataFrame()
    coverage = coverage_summary(predictions, features)
    manifest = _manifest(
        window=window,
        rolling_days=rolling_days,
        empirical_dk1_results=empirical_dk1_results,
        selection=selection,
        alpha=alpha,
        coverage=coverage,
        features=features,
    )
    _write(output_dir, manifest=manifest, predictions=predictions, scores=scores, selection=selection)
    return manifest


def load_hourly_prices(warehouse_path: Path) -> pd.DataFrame:
    """Read DK1 hourly EUR prices from the local warehouse. No download."""

    import duckdb

    connection = duckdb.connect(str(warehouse_path), read_only=True)
    try:
        frame = connection.execute(
            """
            SELECT delivery_time_utc, price_eur, completeness, original_resolution,
                   quarter_count, source_dataset
            FROM price_hour_eur
            WHERE price_area = 'DK1'
            ORDER BY delivery_time_utc
            """
        ).fetchdf()
    finally:
        connection.close()
    return frame


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m dk1_power.forecasting.benchmark",
        description=(
            "Walk-forward DK1 price-history benchmarks P0, P1 and P2. "
            "Reads a local warehouse or a parquet fixture. Does not download data."
        ),
    )
    parser.add_argument("--warehouse", type=Path, default=None, help="Path to dk1.duckdb.")
    parser.add_argument("--prices-parquet", type=Path, default=None, help="Fixture hourly prices.")
    parser.add_argument("--output", type=Path, required=True, help="Directory for forecasts and scores.")
    parser.add_argument("--window", choices=("expanding", "rolling"), default="expanding")
    parser.add_argument("--rolling-days", type=int, default=None)
    parser.add_argument(
        "--synthetic",
        action="store_true",
        help="Mark the report as a fixture. Scores are not DK1 findings.",
    )
    args = parser.parse_args(argv)
    if (args.warehouse is None) == (args.prices_parquet is None):
        print("Pass exactly one of --warehouse or --prices-parquet.", file=sys.stderr)
        return 2
    try:
        if args.warehouse is not None:
            if not args.warehouse.exists():
                print(f"Warehouse not found: {args.warehouse}", file=sys.stderr)
                print("The historical warehouse stays on the local machine and is not downloaded.", file=sys.stderr)
                return 2
            prices = load_hourly_prices(args.warehouse)
            empirical = not args.synthetic
        else:
            prices = pd.read_parquet(args.prices_parquet)
            empirical = False
        manifest = run_price_history_benchmark(
            prices,
            args.output,
            window=args.window,
            rolling_days=args.rolling_days,
            empirical_dk1_results=empirical,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"wrote {args.output}")
    print(f"empirical_dk1_results: {manifest['empirical_dk1_results']}")
    print(f"chosen_ridge_alpha: {manifest['chosen_ridge_alpha']}")
    return 0


def _delivery_dates(
    prices: pd.DataFrame,
    *,
    delivery_start: date | None,
    delivery_end: date | None,
) -> list[date]:
    stamps = pd.to_datetime(prices["delivery_time_utc"], utc=True)
    observed = sorted({wall_time_in_copenhagen(stamp.to_pydatetime()).date() for stamp in stamps})
    if not observed:
        return []
    start = delivery_start or observed[0]
    end = delivery_end or (observed[-1] + timedelta(days=1))
    days: list[date] = []
    cursor = start
    while cursor < end:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _manifest(
    *,
    window: str,
    rolling_days: int | None,
    empirical_dk1_results: bool,
    selection: dict[str, object],
    alpha: float,
    coverage: dict[str, object],
    features: pd.DataFrame,
) -> dict[str, object]:
    periods = sorted({period_name(day) for day in pd.to_datetime(features["delivery_local_date"]).dt.date})
    return {
        "model_version": MODEL_VERSION,
        "empirical_dk1_results": empirical_dk1_results,
        "scores_are_dk1_findings": empirical_dk1_results,
        "origin_rule_id": ORIGIN_RULE_ID,
        "gate_rule_id": GATE_RULE_ID,
        "publication_rule_id": PUBLICATION_RULE_ID,
        "publication_evidence": PUBLICATION_EVIDENCE,
        "window": window,
        "rolling_days": rolling_days,
        "minimum_training_years_enforced": False,
        "refit": "weekly",
        "chosen_ridge_alpha": alpha,
        "feature_names": list(MODEL_FEATURE_COLUMNS),
        "periods_present": periods,
        "period_roles": {name: PERIOD_ROLE[name] for name in periods if name in PERIOD_ROLE},
        "negative_price_probability_reported": False,
        "coverage": coverage,
        "selection": selection,
        "hourly_price_note": (
            "The primary target is the hourly EUR/MWh series. "
            "Through 2025-09-30 21:00 UTC it is the native Elspot price. "
            "From 2025-09-30 22:00 UTC it is the arithmetic mean of four "
            "quarter-hour prices, not a volume-weighted price. "
            "market_resolution records that boundary."
        ),
    }


def _write(
    output_dir: Path,
    *,
    manifest: dict[str, object],
    predictions: pd.DataFrame,
    scores: pd.DataFrame,
    selection: dict[str, object],
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "configuration.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    (output_dir / "selection.json").write_text(json.dumps(selection, indent=2, default=str), encoding="utf-8")
    (output_dir / "coverage.json").write_text(
        json.dumps(manifest["coverage"], indent=2, default=str),
        encoding="utf-8",
    )
    if predictions.empty:
        predictions = pd.DataFrame(columns=list(PREDICTION_COLUMNS))
    predictions.to_parquet(output_dir / "predictions.parquet", index=False)
    scores.to_csv(output_dir / "evaluation.csv", index=False)
    if predictions.empty:
        prospective = pd.DataFrame(columns=list(PREDICTION_COLUMNS))
    else:
        prospective = predictions.iloc[0:0].copy()
    if not predictions.empty and "period" in predictions.columns:
        prospective = predictions.loc[predictions["period"] == "prospective"].copy()
    prospective.to_parquet(output_dir / "prospective_log.parquet", index=False)
    note = {
        "rows": int(len(prospective)),
        "description": PERIOD_ROLE["prospective"],
    }
    (output_dir / "prospective_log.json").write_text(json.dumps(note, indent=2), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
