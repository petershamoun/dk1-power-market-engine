"""Local command for the physical forecast ladder.

Pass the weather root and the settlement warehouse explicitly. A bounded run
uses ``--max-days`` and is not a DK1 finding. Progress is flushed to stderr
after every delivery day.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from dk1_power.physical_forecasting.dataset import build_modelling_frame, estimation_smoke_dates
from dk1_power.physical_forecasting.errors import PhysicalForecastError
from dk1_power.physical_forecasting.run import run_experiment
from dk1_power.weather_data.store import WeatherLayout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m dk1_power.physical_forecasting")
    parser.add_argument("--weather", type=Path, required=True, help="Regional GFS root, for example E:\\dk1-weather.")
    parser.add_argument("--warehouse", type=Path, required=True, help="DuckDB warehouse, dk1.duckdb.")
    parser.add_argument("--output", type=Path, required=True, help="Directory for forecasts and scores.")
    parser.add_argument("--start", required=True, help="Inclusive local delivery date, YYYY-MM-DD.")
    parser.add_argument("--end", required=True, help="Inclusive local delivery date, YYYY-MM-DD.")
    parser.add_argument(
        "--max-days", type=int, default=None, help="Ingestion smoke: read only the first N delivery days."
    )
    parser.add_argument(
        "--estimation-smoke",
        action="store_true",
        help=(
            "Bounded estimation smoke with pre-specified 2023 training days, "
            "February 2024 selection days, and 20-22 January 2025. Not a DK1 result."
        ),
    )
    parser.add_argument(
        "--feature-cache",
        type=Path,
        default=None,
        help="Hourly feature cache. Defaults to the output directory's feature_cache folder.",
    )
    parser.add_argument(
        "--empirical-dk1",
        action="store_true",
        help="Mark scores as DK1 findings. Ignored for --max-days and --estimation-smoke.",
    )
    parser.add_argument(
        "--series",
        action="append",
        default=None,
        help="Series id to fit. Repeatable. Default: all eleven renewable nodes and three consumption series.",
    )
    args = parser.parse_args(argv)
    if args.max_days is not None and args.estimation_smoke:
        print("use either --max-days or --estimation-smoke", file=sys.stderr)
        return 2
    if not args.weather.exists():
        print(f"weather root not found: {args.weather}", file=sys.stderr)
        return 2
    if not args.warehouse.exists():
        print(f"warehouse not found: {args.warehouse}", file=sys.stderr)
        return 2
    try:
        start = _date(args.start)
        end = _date(args.end)
        dates = estimation_smoke_dates(start, end) if args.estimation_smoke else None
        frame, tally = build_modelling_frame(
            WeatherLayout(args.weather),
            args.warehouse,
            start,
            end,
            max_days=args.max_days,
            dates=dates,
            cache_dir=args.output / "feature_cache" if args.feature_cache is None else args.feature_cache,
        )
        args.output.mkdir(parents=True, exist_ok=True)
        tally.variable_table().to_parquet(args.output / "weather_variable_diagnostics.parquet", index=False)
        tally.cell_table().to_parquet(args.output / "weather_cell_diagnostics.parquet", index=False)
        run_experiment(
            frame,
            args.output,
            empirical_dk1_results=bool(args.empirical_dk1),
            bounded=args.max_days is not None or args.estimation_smoke,
            series_ids=None if args.series is None else tuple(args.series),
        )
    except (PhysicalForecastError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise PhysicalForecastError(f"dates must be YYYY-MM-DD, got {text}") from exc


if __name__ == "__main__":
    raise SystemExit(main())
