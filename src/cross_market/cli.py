"""Command line for cross-market features and ex-post tables.

``empirical`` and ``features`` read local DuckDB files. They do not download
prices. If a database is absent the command exits 2 and writes nothing that
could be mistaken for a DK1 result.
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

from cross_market.empirical import describe
from cross_market.features import build_feature_frame, coverage_diagnostics
from cross_market.figures import write_figures
from cross_market.io import DatabaseUnavailable, load_dk1_hours, load_neighbour_hours
from market_data.plan import PERIOD_END, PERIOD_START

SOURCE_NOTE = (
    "Source: Energinet day-ahead prices, hourly EUR/MWh. "
    "Descriptive association only. Not a causal estimate and not a measure of interconnector capacity."
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cross_market")
    sub = parser.add_subparsers(dest="command", required=True)
    empirical = sub.add_parser("empirical", help="Write ex-post tables and figures from the local databases.")
    features = sub.add_parser("features", help="Write the point-in-time feature parquet.")
    for item in (empirical, features):
        item.add_argument("--dk1", type=Path, required=True)
        item.add_argument("--neighbours", type=Path, required=True)
        item.add_argument("--output", type=Path, required=True)
    features.add_argument("--start", type=_date, default=PERIOD_START)
    features.add_argument("--end", type=_date, default=PERIOD_END)
    args = parser.parse_args(argv)
    try:
        dk1 = load_dk1_hours(args.dk1)
        neighbours = load_neighbour_hours(args.neighbours)
    except (DatabaseUnavailable, ValueError) as exc:
        print(str(exc))
        return 2
    if dk1.empty or neighbours.empty:
        print("No empirical findings were computed. One of the price tables is empty.")
        return 2
    if args.command == "empirical":
        return _empirical(dk1, neighbours, args.output)
    return _features(dk1, neighbours, args.output, args.start, args.end)


def _empirical(dk1, neighbours, output: Path) -> int:
    tables = describe(dk1, neighbours)
    output.mkdir(parents=True, exist_ok=True)
    for name, table in tables.items():
        table.to_csv(output / f"{name}.csv", index=False)
    figures = write_figures(tables, output, source_note=SOURCE_NOTE)
    (output / "notes.json").write_text(
        json.dumps(
            {
                "analysis_track": "ex_post",
                "findings_status": "computed_from_the_local_databases_passed_to_this_command",
                "causality": "Associations are descriptive. They are not causal estimates.",
                "capacity": "A small price spread is not evidence of unconstrained interconnector capacity.",
                "figures": [path.name for path in figures],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {output}")
    return 0


def _features(dk1, neighbours, output: Path, start: date, end: date) -> int:
    if start >= end:
        print("The feature window is empty.")
        return 2
    dates = _dates(start, end)
    frame, factor = build_feature_frame(dk1, neighbours, dates)
    output.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(output, index=False)
    coverage_diagnostics(frame).to_csv(output.with_suffix(".coverage.csv"), index=False)
    output.with_suffix(".factor.json").write_text(json.dumps(factor.as_dict(), indent=2) + "\n", encoding="utf-8")
    print(f"rows={len(frame)} factor={factor.status} wrote {output}")
    return 0


def _dates(start: date, end: date) -> list[date]:
    days: list[date] = []
    cursor = start
    while cursor < end:
        days.append(cursor)
        cursor = date.fromordinal(cursor.toordinal() + 1)
    return days


def _date(value: str) -> date:
    return date.fromisoformat(value)
