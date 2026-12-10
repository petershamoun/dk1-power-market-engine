"""P0–P2, restricted LEAR, elastic net, and the ridge architecture comparison.

P0, P1 and P2 keep the Phase 2B definitions. P2's penalty is still chosen by its
own 2024 rule. LEAR, the elastic net, and the two restricted ridge models choose
hyperparameters on the common 2024 hours only. 2025 and 2026 are retrospective
evaluation windows and are not used to choose a specification.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from dk1_power.forecasting.benchmark import (
    _delivery_dates,
    load_hourly_prices,
    select_ridge_alpha,
    selection_history,
)
from dk1_power.forecasting.dm import (
    DM_HAC_LAG,
    DM_LIMITATIONS,
    DM_SENSITIVITY_LAGS,
    paired_daily_mae,
    retrospective_dm_tests,
)
from dk1_power.forecasting.evaluate import coverage_summary, score_predictions
from dk1_power.forecasting.features import ForecastFeatureSet, attach_lear_profiles, dst_profile_report
from dk1_power.forecasting.harness import walk_forward, walk_forward_shared
from dk1_power.forecasting.lear import (
    ADAPTATION_ID,
    CANONICAL_ESTIMATOR,
    ELASTIC_NET_ESTIMATOR,
    IMPLEMENTED_ESTIMATOR,
    LEAR_MIN_ROWS,
    PENALTY_ALPHA_GRID,
    ElasticNetAutoregression,
    LassoEstimatedAutoregression,
    fit_elastic_net_ratios,
)
from dk1_power.forecasting.models import (
    MODEL_VERSION,
    RIDGE_ALPHA_GRID,
    EmpiricalCalendarQuantiles,
    PersistenceWithErrorQuantiles,
    PriceHistoryModel,
    RidgeAutoregression,
    TrainingBatch,
)
from dk1_power.forecasting.origin import GATE_RULE_ID, ORIGIN_RULE_ID
from dk1_power.forecasting.penalised import FitCache
from dk1_power.forecasting.periods import (
    PERIOD_ROLE,
    PROSPECTIVE_START,
    PSEUDO_OOS_START,
    SELECTION_START,
    STRESS_START,
    period_name,
)
from dk1_power.forecasting.prices import MODEL_FEATURE_COLUMNS, PUBLICATION_RULE_ID, PriceBook, build_feature_frame
from dk1_power.forecasting.ridge_compare import (
    RIDGE_HOURLY,
    RIDGE_POOLED,
    RestrictedRidge,
    fit_ridge_family,
)
from dk1_power.forecasting.selection import ForecastCandidate, choose_on_common_sample, eligible_delivery_times

TRANSFORMS: tuple[str, ...] = ("identity", "asinh")
# Two pre-specified windows. 728 days is two 364-day blocks, not a tuned length.
WINDOWS: tuple[tuple[str, int | None], ...] = (("expanding", None), ("rolling", 728))
L1_RATIOS: tuple[float, ...] = (0.25, 0.5, 0.75)
MODEL_IDS: tuple[str, ...] = ("P0", "P1", "P2", RIDGE_POOLED, RIDGE_HOURLY, "LEAR", "EN")
RETROSPECTIVE_WINDOWS: tuple[tuple[str, date, date, str], ...] = (
    ("2025", PSEUDO_OOS_START, STRESS_START, "retrospective_pseudo_out_of_sample"),
    ("2026", STRESS_START, PROSPECTIVE_START, "retrospective_stress"),
    ("2025_2026", PSEUDO_OOS_START, PROSPECTIVE_START, "retrospective_combined"),
)
DM_PAIRS: tuple[tuple[str, str], ...] = (
    ("P0", "P1"),
    ("P2", "P1"),
    (RIDGE_POOLED, "P1"),
    (RIDGE_HOURLY, "P1"),
    ("LEAR", "P1"),
    ("EN", "P1"),
    (RIDGE_POOLED, RIDGE_HOURLY),
    ("LEAR", RIDGE_HOURLY),
    ("EN", RIDGE_HOURLY),
    ("LEAR", RIDGE_POOLED),
    ("EN", RIDGE_POOLED),
)


@dataclass(frozen=True)
class SmokePlan:
    """A short pipeline check. It is not the full specification search."""

    delivery_start: date
    delivery_end: date
    transforms: tuple[str, ...]
    windows: tuple[tuple[str, int | None], ...]
    l1_ratios: tuple[float, ...]
    min_rows: int
    penalty_alphas: tuple[float, ...]
    ridge_alphas: tuple[float, ...]
    empirical_dk1_results: bool = False
    smoke_run: bool = True


def smoke_plan() -> SmokePlan:
    """Delivery dates from 1 October 2023 through 14 January 2024, one specification."""

    return SmokePlan(
        delivery_start=date(2023, 10, 1),
        delivery_end=date(2024, 1, 15),
        transforms=("identity",),
        windows=(("expanding", None),),
        l1_ratios=(0.5,),
        min_rows=28,
        penalty_alphas=(1.0,),
        ridge_alphas=(1.0,),
    )


class Progress:
    """Flushed console progress for a long local run."""

    def __call__(self, message: str) -> None:
        print(f"[dk1-forecast] {message}", file=sys.stderr, flush=True)


def run_strong_price_benchmark(
    prices: pd.DataFrame,
    output_dir: Path,
    *,
    empirical_dk1_results: bool = False,
    transforms: tuple[str, ...] = TRANSFORMS,
    windows: tuple[tuple[str, int | None], ...] = WINDOWS,
    l1_ratios: tuple[float, ...] = L1_RATIOS,
    min_rows: int = LEAR_MIN_ROWS,
    alphas: tuple[float, ...] = PENALTY_ALPHA_GRID,
    hours: tuple[int, ...] | None = None,
    ridge_alphas: tuple[float, ...] = RIDGE_ALPHA_GRID,
    selection_start: date = SELECTION_START,
    selection_end: date = PSEUDO_OOS_START,
    delivery_start: date | None = None,
    delivery_end: date | None = None,
    smoke: bool = False,
    progress: Callable[[str], None] | None = None,
) -> dict[str, object]:
    """Fit the baselines, the restricted LEAR family, and the ridge architectures."""

    report = progress if progress is not None else _silent
    if smoke:
        plan = smoke_plan()
        empirical_dk1_results = False
        transforms = plan.transforms
        windows = plan.windows
        l1_ratios = plan.l1_ratios
        min_rows = plan.min_rows
        alphas = plan.penalty_alphas
        ridge_alphas = plan.ridge_alphas
        delivery_start = plan.delivery_start
        delivery_end = plan.delivery_end
        report(
            "smoke run: "
            f"{plan.delivery_start.isoformat()} through {plan.delivery_end.isoformat()} exclusive, "
            "identity transform, expanding window, one elastic-net weight. "
            "This does not select the full-run specification."
        )
    cache = FitCache()
    feature_set = ForecastFeatureSet()
    report("features: building the hourly price history")
    book = PriceBook.from_frame(prices)
    dates = _delivery_dates(prices, delivery_start=delivery_start, delivery_end=delivery_end)
    features = attach_lear_profiles(build_feature_frame(book, dates), book, progress=report)
    if features.empty:
        raise ValueError("no delivery dates were available for the benchmark")
    dst = dst_profile_report(features)
    report(f"features: {dst['rows_blocked_only_by_dst_profile']} rows blocked only by a missing DST profile hour")
    report("selection: historical P2 ridge penalty")
    ridge = select_ridge_alpha(
        features,
        alphas=ridge_alphas,
        selection_start=selection_start,
        selection_end=selection_end,
        progress=report,
    )
    lear_decision, lear_saved, lear_spec = _select_lear(
        features,
        transforms=transforms,
        windows=windows,
        min_rows=min_rows,
        alphas=alphas,
        hours=hours,
        selection_start=selection_start,
        selection_end=selection_end,
        cache=cache,
        feature_set=feature_set,
        report=report,
    )
    transform = str(lear_spec["transform"])
    window = str(lear_spec["window"])
    rolling = lear_spec["rolling_days"]
    rolling_days = None if rolling is None else int(rolling)
    elastic_decision, elastic_saved, elastic_ratio = _select_elastic_net(
        features,
        ratios=l1_ratios,
        transform=transform,
        window=window,
        rolling_days=rolling_days,
        min_rows=min_rows,
        alphas=alphas,
        hours=hours,
        selection_start=selection_start,
        selection_end=selection_end,
        cache=cache,
        feature_set=feature_set,
        report=report,
    )
    pooled_decision, pooled_saved, pooled_alpha, hourly_decision, hourly_saved, hourly_alpha = _select_ridge_pair(
        features,
        alphas=ridge_alphas,
        transform=transform,
        window=window,
        rolling_days=rolling_days,
        min_rows=min_rows,
        hours=hours,
        selection_start=selection_start,
        selection_end=selection_end,
        feature_set=feature_set,
        report=report,
    )
    report("estimation: continuing the frozen specifications after the 2024 selection window")
    lear_predictions = _continue(
        features,
        lear_saved,
        lambda: LassoEstimatedAutoregression(
            transform=transform,
            min_rows=min_rows,
            alphas=alphas,
            hours=hours,
            cache=cache,
            feature_set=feature_set,
        ),
        window=window,
        rolling_days=rolling_days,
        delivery_start=selection_end,
        report=report,
        label="LEAR evaluation",
    )
    elastic_predictions = _continue(
        features,
        elastic_saved,
        lambda: ElasticNetAutoregression(
            l1_ratio=elastic_ratio,
            transform=transform,
            min_rows=min_rows,
            alphas=alphas,
            hours=hours,
            cache=cache,
            feature_set=feature_set,
        ),
        window=window,
        rolling_days=rolling_days,
        delivery_start=selection_end,
        report=report,
        label="elastic-net evaluation",
    )
    pooled_predictions = _continue(
        features,
        pooled_saved,
        lambda: RestrictedRidge(
            pooled_alpha,
            architecture=RIDGE_POOLED,
            transform=transform,
            min_rows=min_rows,
            hours=hours,
            feature_set=feature_set,
        ),
        window=window,
        rolling_days=rolling_days,
        delivery_start=selection_end,
        report=report,
        label="pooled ridge evaluation",
    )
    hourly_predictions = _continue(
        features,
        hourly_saved,
        lambda: RestrictedRidge(
            hourly_alpha,
            architecture=RIDGE_HOURLY,
            transform=transform,
            min_rows=min_rows,
            hours=hours,
            feature_set=feature_set,
        ),
        window=window,
        rolling_days=rolling_days,
        delivery_start=selection_end,
        report=report,
        label="hour-specific ridge evaluation",
    )
    report("estimation: weekly P0, P1 and P2 baselines")
    ridge_alpha = float(ridge["chosen_alpha"])
    pieces = [
        walk_forward(features, EmpiricalCalendarQuantiles, progress=report, progress_label="P0"),
        walk_forward(features, PersistenceWithErrorQuantiles, progress=report, progress_label="P1"),
        walk_forward(
            features,
            lambda: RidgeAutoregression(ridge_alpha),
            progress=report,
            progress_label="P2",
        ),
        pooled_predictions,
        hourly_predictions,
        lear_predictions,
        elastic_predictions,
    ]
    predictions = pd.concat(pieces, ignore_index=True)
    report("evaluation: scores and retrospective Diebold-Mariano tests")
    scores = score_predictions(predictions, model_ids=MODEL_IDS)
    coverage = coverage_summary(predictions, features)
    coverage["dst_profile"] = dst
    daily = _daily_table(predictions)
    comparisons = retrospective_dm_tests(predictions, DM_PAIRS, windows=RETROSPECTIVE_WINDOWS)
    manifest = _manifest(
        empirical_dk1_results=empirical_dk1_results,
        smoke=smoke,
        ridge=ridge,
        lear=lear_decision,
        elastic=elastic_decision,
        pooled=pooled_decision,
        hourly=hourly_decision,
        coverage=coverage,
        features=features,
        min_rows=min_rows,
        alphas=alphas,
        hours=hours,
        transform=transform,
        window=window,
        rolling_days=rolling_days,
        elastic_ratio=elastic_ratio,
        pooled_alpha=pooled_alpha,
        hourly_alpha=hourly_alpha,
        cache_hits=cache.hits,
        cache_misses=cache.misses,
    )
    _write(output_dir, manifest=manifest, predictions=predictions, scores=scores, daily=daily, comparisons=comparisons)
    report(f"wrote {output_dir}")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m dk1_power.forecasting.strong_benchmark",
        description=(
            "Walk-forward price-history benchmarks. "
            "Reads a local warehouse or a parquet fixture. Does not download data."
        ),
    )
    parser.add_argument("--warehouse", type=Path, default=None, help="Path to dk1.duckdb.")
    parser.add_argument("--prices-parquet", type=Path, default=None, help="Fixture hourly prices.")
    parser.add_argument("--output", type=Path, required=True, help="Directory for forecasts and scores.")
    parser.add_argument(
        "--synthetic",
        action="store_true",
        help="Mark the report as a fixture. Scores are not DK1 findings.",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Bounded pipeline check from 2023-10-01 through 2024-01-14. Not a DK1 result.",
    )
    args = parser.parse_args(argv)
    if (args.warehouse is None) == (args.prices_parquet is None):
        print("Pass exactly one of --warehouse or --prices-parquet.", file=sys.stderr)
        return 2
    progress = Progress()
    try:
        if args.warehouse is not None:
            if not args.warehouse.exists():
                print(f"Warehouse not found: {args.warehouse}", file=sys.stderr)
                print("The historical warehouse stays on the local machine and is not downloaded.", file=sys.stderr)
                return 2
            progress("loading hourly EUR prices from the local warehouse")
            prices = load_hourly_prices(args.warehouse)
            empirical = not args.synthetic and not args.smoke
        else:
            prices = pd.read_parquet(args.prices_parquet)
            empirical = False
        manifest = run_strong_price_benchmark(
            prices,
            args.output,
            empirical_dk1_results=empirical,
            smoke=args.smoke,
            progress=progress,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"wrote {args.output}")
    print(f"empirical_dk1_results: {manifest['empirical_dk1_results']}")
    print(f"smoke_run: {manifest['smoke_run']}")
    print(f"lear_transform: {manifest['lear_transform']}")
    print(f"lear_window: {manifest['lear_window']}")
    print(f"elastic_net_l1_ratio: {manifest['elastic_net_l1_ratio']}")
    print(f"pooled_ridge_alpha: {manifest['pooled_ridge_alpha']}")
    print(f"hourly_ridge_alpha: {manifest['hourly_ridge_alpha']}")
    return 0


def select_lear_specification(
    frame: pd.DataFrame,
    *,
    transforms: tuple[str, ...] = TRANSFORMS,
    windows: tuple[tuple[str, int | None], ...] = WINDOWS,
    min_rows: int = LEAR_MIN_ROWS,
    alphas: tuple[float, ...] = PENALTY_ALPHA_GRID,
    hours: tuple[int, ...] | None = None,
    selection_start: date = SELECTION_START,
    selection_end: date = PSEUDO_OOS_START,
) -> dict[str, object]:
    """Choose the LEAR transform and window on the common 2024 hours."""

    decision, _saved, spec = _select_lear(
        frame,
        transforms=transforms,
        windows=windows,
        min_rows=min_rows,
        alphas=alphas,
        hours=hours,
        selection_start=selection_start,
        selection_end=selection_end,
        cache=FitCache(),
        feature_set=ForecastFeatureSet(),
        report=_silent,
    )
    return {
        "chosen_transform": spec["transform"],
        "chosen_window": spec["window"],
        "chosen_rolling_days": spec["rolling_days"],
        "frozen_before_pseudo_out_of_sample": decision["frozen_before_pseudo_out_of_sample"],
        "criterion": decision["criterion"],
        "candidates": decision["candidates"],
    }


def _select_lear(
    frame: pd.DataFrame,
    *,
    transforms: tuple[str, ...],
    windows: tuple[tuple[str, int | None], ...],
    min_rows: int,
    alphas: tuple[float, ...],
    hours: tuple[int, ...] | None,
    selection_start: date,
    selection_end: date,
    cache: FitCache,
    feature_set: ForecastFeatureSet,
    report: Callable[[str], None],
) -> tuple[dict[str, object], pd.DataFrame, dict[str, object]]:
    history = selection_history(frame, selection_end)
    stored: dict[str, pd.DataFrame] = {}
    specs: dict[str, dict[str, object]] = {}
    candidates: list[ForecastCandidate] = []
    for transform in transforms:
        for window, rolling_days in windows:
            key = f"lear|{transform}|{window}|{rolling_days}"
            report(f"selection: LEAR candidate {transform}, {window}")
            stored[key] = walk_forward(
                history,
                lambda transform=transform: LassoEstimatedAutoregression(
                    transform=transform,
                    min_rows=min_rows,
                    alphas=alphas,
                    hours=hours,
                    cache=cache,
                    feature_set=feature_set,
                ),
                window=window,
                rolling_days=rolling_days,
                refit="daily",
                progress=report,
                progress_label=f"LEAR {transform} {window}",
            )
            specs[key] = {"transform": transform, "window": window, "rolling_days": rolling_days}
            candidates.append(
                ForecastCandidate(
                    key,
                    stored[key],
                    (0.0 if window == "expanding" else 1.0, 0.0 if transform == "identity" else 1.0),
                )
            )
    decision = _choose(history, candidates, feature_set, selection_start, selection_end)
    chosen = str(decision["chosen_key"])
    decision["frozen_before_pseudo_out_of_sample"] = selection_end <= PSEUDO_OOS_START
    decision["specification"] = specs[chosen]
    return decision, stored[chosen], specs[chosen]


def _select_elastic_net(
    frame: pd.DataFrame,
    *,
    ratios: tuple[float, ...],
    transform: str,
    window: str,
    rolling_days: int | None,
    min_rows: int,
    alphas: tuple[float, ...],
    hours: tuple[int, ...] | None,
    selection_start: date,
    selection_end: date,
    cache: FitCache,
    feature_set: ForecastFeatureSet,
    report: Callable[[str], None],
) -> tuple[dict[str, object], pd.DataFrame, float]:
    history = selection_history(frame, selection_end)
    report("selection: elastic-net L1 weights on the frozen LEAR transform and window")

    def fit_models(batch: TrainingBatch) -> list[PriceHistoryModel]:
        return list(
            fit_elastic_net_ratios(
                batch,
                ratios,
                transform=transform,
                min_rows=min_rows,
                alphas=alphas,
                hours=hours,
                feature_set=feature_set,
                cache=cache,
            )
        )

    frames = walk_forward_shared(
        history,
        fit_models,
        n_models=len(ratios),
        window=window,
        rolling_days=rolling_days,
        refit="daily",
        progress=report,
        progress_label="elastic net",
    )
    candidates = [
        ForecastCandidate(f"en|{ratio:g}", frame, (abs(ratio - 0.5), ratio))
        for ratio, frame in zip(ratios, frames, strict=True)
    ]
    decision = _choose(history, candidates, feature_set, selection_start, selection_end)
    chosen = str(decision["chosen_key"])
    ratio = float(chosen.split("|", maxsplit=1)[1])
    decision["chosen_l1_ratio"] = ratio
    decision["frozen_before_pseudo_out_of_sample"] = selection_end <= PSEUDO_OOS_START
    saved = frames[ratios.index(ratio)]
    return decision, saved, ratio


def _select_ridge_pair(
    frame: pd.DataFrame,
    *,
    alphas: tuple[float, ...],
    transform: str,
    window: str,
    rolling_days: int | None,
    min_rows: int,
    hours: tuple[int, ...] | None,
    selection_start: date,
    selection_end: date,
    feature_set: ForecastFeatureSet,
    report: Callable[[str], None],
) -> tuple[dict[str, object], pd.DataFrame, float, dict[str, object], pd.DataFrame, float]:
    history = selection_history(frame, selection_end)
    report("selection: pooled and hour-specific ridge penalties")

    def fit_models(batch: TrainingBatch) -> list[PriceHistoryModel]:
        return list(
            fit_ridge_family(
                batch,
                alphas,
                transform=transform,
                min_rows=min_rows,
                hours=hours,
                feature_set=feature_set,
            )
        )

    frames = walk_forward_shared(
        history,
        fit_models,
        n_models=len(alphas) * 2,
        window=window,
        rolling_days=rolling_days,
        refit="daily",
        progress=report,
        progress_label="ridge architectures",
    )
    pooled_frames: list[tuple[float, pd.DataFrame]] = []
    hourly_frames: list[tuple[float, pd.DataFrame]] = []
    cursor = 0
    for alpha in alphas:
        pooled_frames.append((alpha, frames[cursor]))
        hourly_frames.append((alpha, frames[cursor + 1]))
        cursor += 2
    pooled_decision, pooled_alpha, pooled_saved = _choose_alpha(
        history, pooled_frames, "ridge-p", feature_set, selection_start, selection_end
    )
    hourly_decision, hourly_alpha, hourly_saved = _choose_alpha(
        history, hourly_frames, "ridge-h", feature_set, selection_start, selection_end
    )
    return pooled_decision, pooled_saved, pooled_alpha, hourly_decision, hourly_saved, hourly_alpha


def _choose_alpha(
    history: pd.DataFrame,
    frames: list[tuple[float, pd.DataFrame]],
    prefix: str,
    feature_set: ForecastFeatureSet,
    selection_start: date,
    selection_end: date,
) -> tuple[dict[str, object], float, pd.DataFrame]:
    candidates = [ForecastCandidate(f"{prefix}|{alpha:g}", frame, (alpha,)) for alpha, frame in frames]
    decision = _choose(history, candidates, feature_set, selection_start, selection_end)
    chosen = str(decision["chosen_key"])
    alpha = float(chosen.split("|", maxsplit=1)[1])
    decision["chosen_alpha"] = alpha
    decision["frozen_before_pseudo_out_of_sample"] = selection_end <= PSEUDO_OOS_START
    saved = next(frame for value, frame in frames if value == alpha)
    return decision, alpha, saved


def _choose(
    history: pd.DataFrame,
    candidates: list[ForecastCandidate],
    feature_set: ForecastFeatureSet,
    selection_start: date,
    selection_end: date,
) -> dict[str, object]:
    eligible = eligible_delivery_times(
        history,
        feature_set.design_columns(),
        selection_start=selection_start,
        selection_end=selection_end,
    )
    return choose_on_common_sample(
        candidates,
        eligible,
        selection_start=selection_start,
        selection_end=selection_end,
    )


def _continue(
    frame: pd.DataFrame,
    saved: pd.DataFrame,
    factory: Callable[[], PriceHistoryModel],
    *,
    window: str,
    rolling_days: int | None,
    delivery_start: date,
    report: Callable[[str], None],
    label: str,
) -> pd.DataFrame:
    later = walk_forward(
        frame,
        factory,
        window=window,
        rolling_days=rolling_days,
        refit="daily",
        predict_delivery_start=delivery_start,
        progress=report,
        progress_label=label,
    )
    if saved.empty:
        return later
    if later.empty:
        return saved
    return pd.concat([saved, later], ignore_index=True)


def _silent(_message: str) -> None:
    return None


def _daily_table(predictions: pd.DataFrame) -> pd.DataFrame:
    model_ids = ("P0", "P2", RIDGE_POOLED, RIDGE_HOURLY, "LEAR", "EN")
    rows: list[pd.DataFrame] = []
    for model_id in model_ids:
        daily = paired_daily_mae(predictions, model_id, "P1")
        if daily.empty:
            continue
        table = daily.rename(columns={"mae_a": "mae", "mae_b": "persistence_mae"})
        table.insert(0, "model_id", model_id)
        rows.append(table)
    columns = ["model_id", "delivery_local_date", "mae", "persistence_mae", "n_hours"]
    if not rows:
        return pd.DataFrame(columns=columns)
    return pd.concat(rows, ignore_index=True)


def _manifest(
    *,
    empirical_dk1_results: bool,
    smoke: bool,
    ridge: dict[str, object],
    lear: dict[str, object],
    elastic: dict[str, object],
    pooled: dict[str, object],
    hourly: dict[str, object],
    coverage: dict[str, object],
    features: pd.DataFrame,
    min_rows: int,
    alphas: tuple[float, ...],
    hours: tuple[int, ...] | None,
    transform: str,
    window: str,
    rolling_days: int | None,
    elastic_ratio: float,
    pooled_alpha: float,
    hourly_alpha: float,
    cache_hits: int,
    cache_misses: int,
) -> dict[str, object]:
    periods = sorted({period_name(day) for day in pd.to_datetime(features["delivery_local_date"]).dt.date})
    return {
        "model_version": MODEL_VERSION,
        "adaptation_id": ADAPTATION_ID,
        "empirical_dk1_results": empirical_dk1_results,
        "scores_are_dk1_findings": empirical_dk1_results,
        "smoke_run": smoke,
        "full_specification_search": not smoke,
        "origin_rule_id": ORIGIN_RULE_ID,
        "gate_rule_id": GATE_RULE_ID,
        "publication_rule_id": PUBLICATION_RULE_ID,
        "p0_p1_p2_unchanged": True,
        "p2_selection": "own_sample_mae_on_2024",
        "p2_refit": "weekly",
        "p2_window": "expanding",
        "lear_refit": "daily",
        "lear_transform": transform,
        "lear_window": window,
        "lear_rolling_days": rolling_days,
        "elastic_net_l1_ratio": elastic_ratio,
        "pooled_ridge_alpha": pooled_alpha,
        "hourly_ridge_alpha": hourly_alpha,
        "penalty_alpha_grid": list(alphas),
        "canonical_estimator": CANONICAL_ESTIMATOR,
        "implemented_estimator": IMPLEMENTED_ESTIMATOR,
        "elastic_net_estimator": ELASTIC_NET_ESTIMATOR,
        "hours_estimated": "0-23" if hours is None else list(hours),
        "min_rows": min_rows,
        "baseline_feature_names": list(MODEL_FEATURE_COLUMNS),
        "restricted_design": list(ForecastFeatureSet().design_columns()),
        "dm_hac_lag_days": DM_HAC_LAG,
        "dm_sensitivity_lags": list(DM_SENSITIVITY_LAGS),
        "dm_used_for_selection": False,
        "dm_limitations": DM_LIMITATIONS,
        "fit_cache_hits": cache_hits,
        "fit_cache_misses": cache_misses,
        "negative_price_probability_reported": False,
        "periods_present": periods,
        "period_roles": {name: PERIOD_ROLE[name] for name in periods if name in PERIOD_ROLE},
        "ridge_selection": ridge,
        "lear_selection": lear,
        "elastic_net_selection": elastic,
        "pooled_ridge_selection": pooled,
        "hourly_ridge_selection": hourly,
        "coverage": coverage,
        "published_lear": {
            "day_length": 24,
            "lag_days": [1, 2, 3, 7],
            "weekday_indicators": "Monday-Saturday dummies, Sunday in the intercept",
            "estimator": "LASSO by least-angle regression with AIC",
            "exogenous": "day-ahead fundamental forecasts in the published model",
        },
        "dk1_adaptation": {
            "id": ADAPTATION_ID,
            "day_length": "23, 24 or 25 local hours",
            "price_hours": "occurrence 1 of local hours 0-23; a missing hour stays missing",
            "repeated_autumn_hour": (
                "separate target; occurrence-1 hour-2 forecast plus the training-sample mean spread"
            ),
            "weekday_indicators": "same Monday-Saturday encoding as the restricted published design",
            "exogenous_included": False,
        },
        "architecture_comparison": {
            "pooled_model": RIDGE_POOLED,
            "hour_specific_model": RIDGE_HOURLY,
            "shared": [
                "restricted price-history predictors",
                "weekday indicators",
                "training rows",
                "price transform",
                "column centre and scale",
                "unpenalised hour-specific intercepts",
                "penalised slopes",
                "estimation window",
                "daily refit",
                "autumn-hour spread",
            ],
            "pooled": "one slope vector and a separate intercept for each occurrence-1 local hour",
            "hour_specific": "a separate slope vector and intercept for each occurrence-1 local hour",
            "isolates": "hour-specific predictor slopes",
        },
    }


def _write(
    output_dir: Path,
    *,
    manifest: dict[str, object],
    predictions: pd.DataFrame,
    scores: pd.DataFrame,
    daily: pd.DataFrame,
    comparisons: pd.DataFrame,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "configuration.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    selection = {
        "ridge_p2": manifest["ridge_selection"],
        "lear": manifest["lear_selection"],
        "elastic_net": manifest["elastic_net_selection"],
        "pooled_ridge": manifest["pooled_ridge_selection"],
        "hourly_ridge": manifest["hourly_ridge_selection"],
    }
    (output_dir / "selection.json").write_text(json.dumps(selection, indent=2, default=str), encoding="utf-8")
    (output_dir / "coverage.json").write_text(json.dumps(manifest["coverage"], indent=2, default=str), encoding="utf-8")
    predictions.to_parquet(output_dir / "predictions.parquet", index=False)
    scores.to_csv(output_dir / "evaluation.csv", index=False)
    daily.to_csv(output_dir / "daily_mae.csv", index=False)
    comparisons.to_csv(output_dir / "dm_tests.csv", index=False)


if __name__ == "__main__":
    raise SystemExit(main())
