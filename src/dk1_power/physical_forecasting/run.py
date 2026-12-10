"""Fit the physical ladder and write local outputs.

S0 and S1 are always issued. S2 and S3 each freeze the representation,
pooled or hour-specific structure, and ridge penalty that won on the common
2024 sample. 2025 and 2026 are scored after that freeze. They are not used
to choose it. A series with no finite 2024 label does not receive a
regression: its specification is not chosen from later years.

The eleven renewable nodes are fitted independently. Reconciliation is not
applied, and a negative point forecast is not clipped. One series is written
before the next series is retained.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from dk1_power.forecasting.origin import as_utc
from dk1_power.forecasting.periods import PSEUDO_OOS_START, SELECTION_START
from dk1_power.forecasting.physical_contract import issue_base_forecast
from dk1_power.physical_forecasting import MODEL_FAMILY
from dk1_power.physical_forecasting.errors import PhysicalForecastError
from dk1_power.physical_forecasting.feature_cache import FEATURE_CACHE_VERSION
from dk1_power.physical_forecasting.features import representations_for
from dk1_power.physical_forecasting.labels import CONSUMPTION_LEVEL, definition_applies, series_catalog
from dk1_power.physical_forecasting.metrics import evaluation_table, forecast_coverage
from dk1_power.physical_forecasting.models import (
    MIN_SEASONAL_CELL,
    RIDGE_ALPHA_GRID,
    EligiblePersistence,
    PhysicalRidge,
    RidgeVolume,
    SeasonalMean,
)
from dk1_power.physical_forecasting.walk import HISTORY_START, attach_persistence, walk_forward

# One issued forecast. forecast_id repeats across hours and is not unique.
FORECAST_KEY = ("series_id", "model_id", "origin_at_utc", "delivery_time_utc")

PHYSICAL_EVIDENCE = (
    "Reconstructed day-ahead physical forecast. Not verified. "
    "Weather uses the reconstructed GFS eligibility clock. "
    "Settlement labels use the D+16 08:30 Europe/Copenhagen embargo and may still be revised. "
    "This warehouse stores no settlement vintage. "
    "A regression specification selected on 2024 settlement labels was not known at earlier forecast origins."
)

RESIDUAL_COLUMNS = (
    "forecast_id",
    "model_id",
    "model_version",
    "series_id",
    "definition_id",
    "origin_at_utc",
    "delivery_time_utc",
    "refit_origin_at_utc",
    "label_available_at_utc",
    "residual_available_at_utc",
    "residual_role",
    "residual_mwh",
    "horizon_hours",
    "training_label_latest_delivery_utc",
    "training_label_available_through_utc",
    "specification_timing",
    "specification_known_at_utc",
    "specification_known_at_origin",
)


def run_experiment(
    frame: pd.DataFrame,
    output_dir: Path,
    *,
    empirical_dk1_results: bool,
    bounded: bool,
    alphas: tuple[float, ...] = RIDGE_ALPHA_GRID,
    min_cell: int = MIN_SEASONAL_CELL,
    series_ids: tuple[str, ...] | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, object]:
    """Walk every requested series and write that series before retaining the next."""

    report = _progress if progress is None else progress
    findings = bool(empirical_dk1_results) and not bounded
    catalog = [item for item in series_catalog() if series_ids is None or item["series_id"] in series_ids]
    if not catalog:
        raise ValueError("no series were selected")
    output_dir.mkdir(parents=True, exist_ok=True)
    selection_rows: list[dict[str, object]] = []
    score_rows: list[pd.DataFrame] = []
    coverage: list[dict[str, object]] = []
    for spec in catalog:
        report(f"series {spec['series_id']} fitting")
        series = _series_frame(frame, spec)
        known_at = _specification_known_at(series)
        issued = _fit_series(series, spec, alphas=alphas, min_cell=min_cell, known_at=known_at, report=report)
        selection_rows.append(issued["selection"])
        parts: list[pd.DataFrame] = issued["parts"]
        if parts:
            combined = pd.concat(parts, ignore_index=True)
            model_ids = tuple(dict.fromkeys(combined["model_id"].tolist()))
            score_rows.append(evaluation_table(combined, model_ids))
            coverage.extend(forecast_coverage(combined))
            _write_series(output_dir, combined)
            del combined
        del parts
        del series
    scores = pd.concat(score_rows, ignore_index=True) if score_rows else pd.DataFrame()
    scores.to_csv(output_dir / "evaluation.csv", index=False)
    (output_dir / "selection.json").write_text(json.dumps(selection_rows, indent=2), encoding="utf-8")
    (output_dir / "coverage.json").write_text(json.dumps(coverage, indent=2), encoding="utf-8")
    configuration = _configuration(findings=findings, bounded=bounded, alphas=alphas, min_cell=min_cell)
    (output_dir / "configuration.json").write_text(json.dumps(configuration, indent=2), encoding="utf-8")
    report(f"wrote {output_dir}")
    model_ids = tuple(dict.fromkeys(item["model_id"] for item in coverage))
    return {
        "empirical_dk1_results": findings,
        "series": [item["series_id"] for item in catalog],
        "models": model_ids,
    }


def _fit_series(
    series: pd.DataFrame,
    spec: dict[str, str],
    *,
    alphas: tuple[float, ...],
    min_cell: int,
    known_at: datetime | None,
    report: Callable[[str], None],
) -> dict[str, object]:
    parts: list[pd.DataFrame] = []
    report(f"series {spec['series_id']} model S0 walking")
    seasonal = _prepare_issued(
        walk_forward(series, lambda min_cell=min_cell: SeasonalMean(min_cell)),
        timing="prespecified",
        known_at=None,
    )
    report(f"series {spec['series_id']} model S0 rows={len(seasonal)}")
    parts.append(seasonal)
    report(f"series {spec['series_id']} model S1 walking")
    persistence = _prepare_issued(walk_forward(series, EligiblePersistence), timing="prespecified", known_at=None)
    report(f"series {spec['series_id']} model S1 rows={len(persistence)}")
    parts.append(persistence)
    frozen = _freeze_regressions(series, alphas=alphas, known_at=known_at, report=report)
    for factory in frozen["factories"]:
        report(f"series {spec['series_id']} model final regression walking")
        walked = _prepare_issued(
            walk_forward(series, factory),
            timing="selected_on_2024",
            known_at=known_at,
        )
        report(f"series {spec['series_id']} model {walked['model_id'].iloc[0]} rows={len(walked)}")
        parts.append(walked)
    return {"parts": parts, "selection": {"series_id": spec["series_id"], **frozen["summary"]}}


def _regression_factory(
    builder: type[RidgeVolume],
    names: tuple[str, ...],
    alpha: float,
    structure: str,
    representation: str,
) -> Callable[[], RidgeVolume]:
    def factory() -> RidgeVolume:
        return builder(names, alpha, structure=structure, representation=representation)

    return factory


def selection_history(frame: pd.DataFrame, selection_end: date = PSEUDO_OOS_START) -> pd.DataFrame:
    """Drop delivery dates on or after the pseudo-out-of-sample window."""

    if frame.empty:
        return frame
    local_dates = pd.to_datetime(frame["delivery_local_date"]).dt.date
    return frame.loc[local_dates < selection_end].copy()


def score_selection_candidates(
    candidates: list[tuple[dict[str, object], pd.DataFrame]],
) -> list[dict[str, object]]:
    """Score candidates on the common finite 2024 hours.

    A candidate that misses an hour does not receive its own easier sample.
    Hours that are not finite for every scored candidate leave the comparison.
    Coverage is returned separately and is not part of the ranking.
    A candidate with no finite 2024 point is not scored and does not define
    the common sample.
    """

    prepared = [(meta, _compact_2024(frame)) for meta, frame in candidates]
    scored = [item for item in prepared if int(item[1]["n_own"]) > 0]
    common: set[str] | None = None
    for _meta, compact in scored:
        keys = compact["keys"]
        common = keys if common is None else common & keys
    common_keys = common or set()
    rows: list[dict[str, object]] = []
    for meta, compact in prepared:
        if int(compact["n_own"]) == 0 or not common_keys:
            mae = None
            n_common = 0
        else:
            errors = [compact["errors"][key] for key in common_keys]
            mae = float(np.mean(errors))
            n_common = len(common_keys)
        eligible = int(compact["n_eligible"])
        own = int(compact["n_own"])
        rows.append(
            {
                **meta,
                "n_common": n_common,
                "mae": mae,
                "n_own": own,
                "n_eligible": eligible,
                "coverage": None if eligible == 0 else own / eligible,
            }
        )
    return rows


def _freeze_regressions(
    series: pd.DataFrame,
    *,
    alphas: tuple[float, ...],
    known_at: datetime | None,
    report: Callable[[str], None],
) -> dict[str, object]:
    known_text = None if known_at is None else as_utc(known_at).isoformat()
    if not _has_selection_sample(series):
        report(f"series {series['series_id'].iloc[0]} regression withheld; no 2024 selection sample")
        return {
            "factories": [],
            "summary": {
                "policy": "regression_withheld",
                "reason": (
                    "No finite 2024 label is available, so the regression specification is withheld. "
                    "It is not chosen from 2025 or 2026 errors."
                ),
                "specification_known_at_utc": known_text,
                "grid": [],
                "chosen": {"S2": None, "S3": None},
            },
        }
    history = selection_history(series)
    representations = representations_for(str(series["series_id"].iloc[0]))
    grid: list[dict[str, object]] = []
    factories = []
    chosen: dict[str, dict[str, object] | None] = {}
    for model_id, builder in (("S2", RidgeVolume), ("S3", PhysicalRidge)):
        candidates: list[tuple[dict[str, object], pd.DataFrame]] = []
        for representation, names in representations.items():
            for structure in ("pooled", "hour"):
                for alpha in alphas:
                    report(
                        f"series {series['series_id'].iloc[0]} model {model_id} "
                        f"rep {representation} structure {structure} alpha {alpha:g} fitting"
                    )
                    predictions = _apply_definition_window(
                        walk_forward(history, _regression_factory(builder, names, alpha, structure, representation))
                    )
                    meta = {
                        "model_id": model_id,
                        "representation": representation,
                        "structure": structure,
                        "alpha": alpha,
                    }
                    candidates.append((meta, predictions))
        rows = score_selection_candidates(candidates)
        del candidates
        grid.extend(rows)
        for row in rows:
            report(
                f"series {series['series_id'].iloc[0]} model {row['model_id']} "
                f"rep {row['representation']} structure {row['structure']} alpha {row['alpha']} "
                f"n_common {row['n_common']} mae_common {row['mae']} "
                f"n_own {row['n_own']} coverage {row['coverage']}"
            )
        winner = _choose(rows)
        chosen[model_id] = winner
        if winner is None:
            continue
        names = representations[str(winner["representation"])]
        factories.append(
            _regression_factory(
                builder,
                names,
                float(winner["alpha"]),
                str(winner["structure"]),
                str(winner["representation"]),
            )
        )
    return {
        "factories": factories,
        "summary": {
            "policy": "selected_on_2024_common_sample",
            "reason": (
                "Representation, pooled or hour-specific estimation, and the ridge penalty "
                "are chosen on the common finite 2024 hours. Coverage is reported and is not the criterion."
            ),
            "specification_known_at_utc": known_text,
            "grid": grid,
            "chosen": chosen,
        },
    }


def _has_selection_sample(series: pd.DataFrame) -> bool:
    window = _applicable_selection_rows(series)
    if window.empty:
        return False
    target = pd.to_numeric(window["target_mwh"], errors="coerce").to_numpy(dtype=float)
    return bool(np.isfinite(target).any())


def _specification_known_at(series: pd.DataFrame) -> datetime | None:
    """When the last finite applicable 2024 selection label becomes eligible.

    The selected specification is not known at origins before this clock.
    """

    window = _applicable_selection_rows(series)
    if window.empty or "label_available_at_utc" not in window.columns:
        return None
    target = pd.to_numeric(window["target_mwh"], errors="coerce").to_numpy(dtype=float)
    stamps = pd.to_datetime(window["label_available_at_utc"], utc=True)
    usable = stamps[np.isfinite(target)]
    if usable.empty or bool(usable.isna().all()):
        return None
    return as_utc(usable.max().to_pydatetime())


def _applicable_selection_rows(series: pd.DataFrame) -> pd.DataFrame:
    window = _selection_window(series)
    if window.empty:
        return window
    applicable = _applicable_mask(window)
    return window.loc[applicable]


def _applicable_mask(frame: pd.DataFrame) -> np.ndarray:
    return np.asarray(
        [
            definition_applies(str(series_id), pd.Timestamp(delivery).to_pydatetime())
            for series_id, delivery in zip(frame["series_id"], frame["delivery_time_utc"], strict=True)
        ],
        dtype=bool,
    )


def _selection_window(series: pd.DataFrame) -> pd.DataFrame:
    history = selection_history(series)
    if history.empty:
        return history
    local_dates = pd.to_datetime(history["delivery_local_date"]).dt.date
    return history.loc[(local_dates >= SELECTION_START) & (local_dates < PSEUDO_OOS_START)]


def _compact_2024(frame: pd.DataFrame) -> dict[str, object]:
    window = _selection_window(frame)
    if "definition_applicable" in window.columns:
        window = window.loc[window["definition_applicable"]]
    if window.empty:
        return {"n_eligible": 0, "n_own": 0, "keys": set(), "errors": {}}
    actual = pd.to_numeric(window["target_mwh"], errors="coerce").to_numpy(dtype=float)
    point = pd.to_numeric(window["point_mwh"], errors="coerce").to_numpy(dtype=float)
    eligible = np.isfinite(actual)
    own = eligible & np.isfinite(point)
    keys: set[str] = set()
    errors: dict[str, float] = {}
    deliveries = pd.to_datetime(window["delivery_time_utc"], utc=True)
    for delivery, is_own, error in zip(deliveries, own, np.abs(actual - point), strict=True):
        if not is_own:
            continue
        key = pd.Timestamp(delivery).isoformat()
        keys.add(key)
        errors[key] = float(error)
    return {"n_eligible": int(eligible.sum()), "n_own": int(own.sum()), "keys": keys, "errors": errors}


def _choose(rows: list[dict[str, object]]) -> dict[str, object] | None:
    eligible = [row for row in rows if row["mae"] is not None and int(row["n_common"]) > 0]
    if not eligible:
        return None
    return min(
        eligible,
        key=lambda row: (
            float(row["mae"]),
            float(row["alpha"]),
            0 if row["structure"] == "pooled" else 1,
            str(row["representation"]),
        ),
    )


def _series_frame(frame: pd.DataFrame, spec: dict[str, str]) -> pd.DataFrame:
    out = frame.copy()
    out["series_id"] = spec["series_id"]
    out["definition_id"] = spec["definition_id"]
    out["node_level"] = spec["node_level"]
    out["target_mwh"] = pd.to_numeric(frame[spec["column"]], errors="coerce")
    return attach_persistence(out)


def _prepare_issued(frame: pd.DataFrame, *, timing: str, known_at: datetime | None) -> pd.DataFrame:
    if frame.empty:
        return frame
    out = frame.copy()
    out["specification_timing"] = timing
    if timing == "prespecified" or known_at is None:
        out["specification_known_at_utc"] = pd.NaT
        out["specification_known_at_origin"] = timing == "prespecified"
    else:
        known = pd.Timestamp(as_utc(known_at))
        out["specification_known_at_utc"] = known
        origins = pd.to_datetime(out["origin_at_utc"], utc=True)
        out["specification_known_at_origin"] = origins >= known
    return _apply_definition_window(out)


def _apply_definition_window(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return frame
    applicable = [
        definition_applies(str(series_id), pd.Timestamp(delivery).to_pydatetime())
        for series_id, delivery in zip(frame["series_id"], frame["delivery_time_utc"], strict=True)
    ]
    out = frame.copy()
    out["definition_applicable"] = applicable
    outside = ~np.asarray(applicable, dtype=bool)
    if outside.any():
        out.loc[outside, "point_mwh"] = np.nan
        out.loc[outside, "residual_mwh"] = np.nan
        out.loc[outside, "residual_available_at_utc"] = pd.NaT
    return out


def _write_series(output_dir: Path, combined: pd.DataFrame) -> None:
    _require_unique(combined)
    for model_id, part in combined.groupby("model_id", sort=False):
        series_id = str(part["series_id"].iloc[0])
        kind = "consumption_predictions" if str(part["node_level"].iloc[0]) == CONSUMPTION_LEVEL else "predictions"
        directory = output_dir / kind / series_id
        directory.mkdir(parents=True, exist_ok=True)
        table = part if kind == "consumption_predictions" else _hierarchy_contract(part)
        if kind == "consumption_predictions":
            table = _stamp_frame(table)
        table.to_parquet(directory / f"{model_id}.parquet", index=False)
        del table
    if str(combined["node_level"].iloc[0]) == CONSUMPTION_LEVEL:
        return
    finite = pd.to_numeric(combined["residual_mwh"], errors="coerce").to_numpy(dtype=float)
    keep = np.isfinite(finite) & combined["definition_applicable"].to_numpy(dtype=bool)
    residual_dir = output_dir / "residuals"
    residual_dir.mkdir(parents=True, exist_ok=True)
    combined.loc[keep, list(RESIDUAL_COLUMNS)].to_parquet(
        residual_dir / f"{combined['series_id'].iloc[0]}.parquet",
        index=False,
    )


def _require_unique(frame: pd.DataFrame) -> None:
    keys = frame.loc[:, list(FORECAST_KEY)]
    if keys.duplicated().any():
        raise PhysicalForecastError(
            "forecast records are not unique on series_id, model_id, origin_at_utc, delivery_time_utc"
        )


def _stamp_frame(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    for column in (
        "origin_at_utc",
        "gate_closure_at_utc",
        "delivery_time_utc",
        "refit_origin_at_utc",
        "feature_available_at_utc",
        "label_available_at_utc",
        "residual_available_at_utc",
        "training_label_latest_delivery_utc",
        "training_label_available_through_utc",
        "specification_known_at_utc",
    ):
        if column in out.columns:
            out[column] = pd.to_datetime(out[column], utc=True)
    return out


def _hierarchy_contract(frame: pd.DataFrame) -> pd.DataFrame:
    records = [_issued_from_row(row) for row in frame.itertuples(index=False)]
    table = pd.DataFrame.from_records(records)
    for column in (
        "origin_at_utc",
        "delivery_time_utc",
        "refit_origin_at_utc",
        "published_at_utc",
        "training_available_through_utc",
        "training_label_latest_delivery_utc",
        "label_available_at_utc",
        "residual_available_at_utc",
        "specification_known_at_utc",
    ):
        table[column] = pd.to_datetime(table[column], utc=True)
    return table


def _issued_from_row(row: object) -> dict[str, object]:
    point = row.point_mwh
    base = float(point) if isinstance(point, int | float | np.floating) and np.isfinite(point) else None
    available = _optional_time(row.training_label_available_through_utc)
    record = issue_base_forecast(
        model_id=str(row.model_id),
        model_version=str(row.model_version),
        series_id=str(row.series_id),
        definition_id=str(row.definition_id),
        node_level=str(row.node_level),
        origin_at_utc=pd.Timestamp(row.origin_at_utc).to_pydatetime(),
        delivery_time_utc=pd.Timestamp(row.delivery_time_utc).to_pydatetime(),
        horizon_hours=float(row.horizon_hours),
        availability_track="reconstructed",
        availability_evidence=PHYSICAL_EVIDENCE,
        training_available_through_utc=available,
        training_label_count=int(row.training_label_count),
        base_point=base,
    )
    return {
        "forecast_id": row.forecast_id,
        "model_id": record.model_id,
        "model_version": record.model_version,
        "series_id": record.series_id,
        "definition_id": record.definition_id,
        "node_level": record.node_level,
        "origin_at_utc": record.origin_at_utc,
        "delivery_time_utc": record.delivery_time_utc,
        "refit_origin_at_utc": _optional_time(row.refit_origin_at_utc),
        "horizon_hours": record.horizon_hours,
        "unit": record.unit,
        "availability_track": record.availability_track,
        "availability_evidence": record.availability_evidence,
        "published_at_utc": record.published_at_utc,
        "training_available_through_utc": record.training_available_through_utc,
        "training_label_latest_delivery_utc": _optional_time(row.training_label_latest_delivery_utc),
        "training_label_count": record.training_label_count,
        "label_available_at_utc": _optional_time(row.label_available_at_utc),
        "residual_available_at_utc": _optional_time(row.residual_available_at_utc),
        "residual_role": row.residual_role,
        "base_point": record.base_point,
        "reconciled_point": record.reconciled_point,
        "target_mwh": None if pd.isna(row.target_mwh) else float(row.target_mwh),
        "residual_mwh": None if pd.isna(row.residual_mwh) else float(row.residual_mwh),
        "definition_applicable": bool(row.definition_applicable),
        "specification_timing": row.specification_timing,
        "specification_known_at_utc": _optional_time(row.specification_known_at_utc),
        "specification_known_at_origin": bool(row.specification_known_at_origin),
        "period": row.period,
        "season": row.season,
        "local_hour": int(row.local_hour),
        "local_year": int(row.local_year),
    }


def _optional_time(value: object) -> datetime | None:
    if value is None or pd.isna(value):
        return None
    return as_utc(pd.Timestamp(value).to_pydatetime())


def _configuration(
    *,
    findings: bool,
    bounded: bool,
    alphas: tuple[float, ...],
    min_cell: int,
) -> dict[str, object]:
    return {
        "model_family": MODEL_FAMILY,
        "empirical_dk1_results": findings,
        "bounded_run": bounded,
        "history_start": HISTORY_START.isoformat(),
        "selection_start": SELECTION_START.isoformat(),
        "pseudo_oos_start": PSEUDO_OOS_START.isoformat(),
        "ridge_alpha_grid": list(alphas),
        "seasonal_min_cell": min_cell,
        "availability_evidence": PHYSICAL_EVIDENCE,
        "forecast_key": list(FORECAST_KEY),
        "selection": (
            "S2 and S3 candidates are compared on the common finite 2024 hours. "
            "Candidate coverage is reported and is not the selection criterion."
        ),
        "residual_roles": {
            "development": "Delivery dates before 2024. A 2024-selected regression was not known at these origins.",
            "selection": "2024 deliveries. These residuals chose the regression specification.",
            "retrospective_evaluation": (
                "2025 and 2026 deliveries. For S2 and S3 this is chronological only where "
                "specification_known_at_origin is true."
            ),
        },
        "post_break_gross_consumption": (
            "S2 and S3 are withheld when a series has no finite 2024 selection label. "
            "The post-September 2026 gross series is in that position. S0 and S1 remain, "
            "and points outside a definition window are not valid forecasts."
        ),
        "feature_cache_version": FEATURE_CACHE_VERSION,
        "reconciliation": "not implemented",
        "gradient_boosting": "specified as S4 and not fitted; LightGBM is not a locked dependency",
        "spatial_weights": "unweighted geographic masks; installed capacity is not used",
        "negative_forecasts": "retained",
    }


def _progress(line: str) -> None:
    import sys

    print(line, file=sys.stderr, flush=True)
