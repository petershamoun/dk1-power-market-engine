"""Command line for planning, ingestion, coverage and queries.

``--output``, ``--temp`` and ``--cache`` are global arguments. They must
appear before ``plan``, ``ingest``, ``coverage`` or ``query``. On Windows
put all three directories on ``E:``. The process then points ``TMP``,
``TEMP``, ``TMPDIR``, ``tempfile.tempdir`` and ``XDG_CACHE_HOME`` at those
directories before any archive read.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

from dk1_power.weather_data.acquire import IngestConfig, default_output, ingest
from dk1_power.weather_data.availability import KnownDelay
from dk1_power.weather_data.coverage import coverage, planned_summary
from dk1_power.weather_data.errors import PlanError, WeatherError
from dk1_power.weather_data.plan import plan_window
from dk1_power.weather_data.query import series_on_delivery_hours, variable_unit
from dk1_power.weather_data.store import WeatherLayout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m dk1_power.weather_data")
    parser.add_argument("--output", type=Path, default=None, help="Weather root. On Windows use E:\\dk1-weather.")
    parser.add_argument("--temp", type=Path, default=None, help="Scratch directory. On Windows use a folder on E:.")
    parser.add_argument("--cache", type=Path, default=None, help="Cache directory. On Windows use a folder on E:.")
    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="Write an acquisition plan without opening the archive.")
    _add_dates(plan)
    plan.add_argument(
        "--delay", action="append", default=[], metavar="INIT,AVAILABLE_AT", help="Known delay, UTC instants."
    )

    fetch = sub.add_parser("ingest", help="Download planned runs within a transfer budget.")
    _add_dates(fetch)
    fetch.add_argument("--transfer-budget-mb", type=float, required=True)
    fetch.add_argument("--max-runs", type=int, default=None)
    fetch.add_argument("--attempts", type=int, default=4)
    fetch.add_argument("--refresh", action="store_true")
    fetch.add_argument("--delay", action="append", default=[])

    cover = sub.add_parser("coverage", help="Compare the plan with stored snapshots.")
    _add_dates(cover)

    query = sub.add_parser("query", help="Print one aligned series for a delivery day.")
    query.add_argument("--delivery-date", required=True)
    query.add_argument("--variable", required=True)
    query.add_argument("--latitude", type=float, default=None)
    query.add_argument("--longitude", type=float, default=None)

    args = parser.parse_args(argv)
    layout = WeatherLayout(
        default_output(None if args.output is None else str(args.output)), temp=args.temp, cache=args.cache
    )
    configure_local_dirs(layout.temp, layout.cache)
    try:
        if args.command == "plan":
            return _plan(args, layout)
        if args.command == "ingest":
            return _ingest(args, layout)
        if args.command == "coverage":
            return _coverage(args, layout)
        if args.command == "query":
            return _query(args, layout)
    except (PlanError, WeatherError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"unknown command {args.command}", file=sys.stderr)
    return 2


def _add_dates(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--start", required=True, help="Inclusive local delivery date, YYYY-MM-DD.")
    parser.add_argument("--end", required=True, help="Inclusive local delivery date, YYYY-MM-DD.")


def _plan(args: argparse.Namespace, layout: WeatherLayout) -> int:
    runs = plan_window(_date(args.start), _date(args.end), _delays(args.delay))
    summary = planned_summary(runs)
    layout.ensure()
    path = layout.root / "plan.json"
    payload = {
        "summary": summary,
        "runs": [
            {
                "delivery_local_date": item.delivery_local_date.isoformat(),
                "init_time_utc": None if item.init_time_utc is None else item.init_time_utc.isoformat(),
                "role": item.role,
                "lead_start": None if not item.lead_hours else item.lead_hours[0],
                "lead_end": None if not item.lead_hours else item.lead_hours[-1],
                "local_hour_count": item.local_hour_count,
                "status": item.status,
                "source_incomplete": item.source_incomplete,
                "availability_evidence": item.availability_evidence,
                "earliest_eligible_at_utc": None
                if item.earliest_eligible_at_utc is None
                else item.earliest_eligible_at_utc.isoformat(),
                "estimated_bytes": item.estimated_bytes,
                "rejection": item.rejection,
            }
            for item in runs
        ],
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps(summary))
    print(f"wrote {path}")
    return 0


def _ingest(args: argparse.Namespace, layout: WeatherLayout) -> int:
    from dk1_power.weather_data.reader import DynamicalReader

    runs = plan_window(_date(args.start), _date(args.end), _delays(args.delay))
    planned = [item for item in runs if item.status == "planned"]
    if args.max_runs is not None:
        planned = planned[: args.max_runs]
    reader = DynamicalReader()
    report = ingest(
        tuple(planned),
        reader,
        layout,
        IngestConfig(
            budget_bytes=int(args.transfer_budget_mb * 1_000_000),
            attempts=args.attempts,
            backoff_seconds=1.0,
            refresh=args.refresh,
        ),
    )
    print(
        json.dumps(
            {
                "batch_id": report.batch_id,
                "payload_bytes": report.payload_bytes,
                "network_bytes": report.network_bytes,
                "bytes_transferred": report.bytes_transferred,
                "completed": len(report.completed),
                "skipped": len(report.skipped),
                "missing": len(report.missing),
                "failed": len(report.failed),
                "stopped_for_budget": report.stopped_for_budget,
                "snapshot_id": reader.identity.snapshot_id,
                "dataset_version": reader.identity.dataset_version,
                "archive_written_at_utc": reader.identity.archive_written_at_utc.isoformat()
                if reader.identity.archive_written_at_utc
                else "",
                "batch_started_at_utc": report.batch_started_at_utc,
                "manifest": report.manifest_path,
            }
        )
    )
    if report.failed:
        return 4
    if report.stopped_for_budget:
        return 3
    return 0


def _coverage(args: argparse.Namespace, layout: WeatherLayout) -> int:
    report = coverage(layout, _date(args.start), _date(args.end))
    print(json.dumps(report.__dict__))
    return 0


def _query(args: argparse.Namespace, layout: WeatherLayout) -> int:
    record, _stamps, values = series_on_delivery_hours(
        layout,
        _date(args.delivery_date),
        args.variable,
        latitude=args.latitude,
        longitude=args.longitude,
    )
    finite = [float(item) for item in values if item == item]
    print(
        json.dumps(
            {
                "variable": args.variable,
                "unit": variable_unit(args.variable),
                "init_time_utc": record.init_time_utc,
                "availability_track": record.availability_track,
                "availability_evidence": record.availability_evidence,
                "published_at_utc": record.published_at_utc,
                "n": int(values.size),
                "finite": len(finite),
                "first": None if not finite else finite[0],
            }
        )
    )
    return 0


def _date(text: str) -> date:
    return date.fromisoformat(text)


def _delays(items: list[str]) -> tuple[KnownDelay, ...]:
    delays: list[KnownDelay] = []
    for item in items:
        init_text, available_text = item.split(",", 1)
        delays.append(
            KnownDelay(
                init_time_utc=datetime.fromisoformat(init_text),
                available_at_utc=datetime.fromisoformat(available_text),
                note="command-line delay",
            )
        )
    return tuple(delays)


def configure_local_dirs(temp: Path, cache: Path) -> None:
    """Point process scratch and cache paths at the configured directories.

    ``tempfile.tempdir`` is set explicitly. Assigning ``TMP`` after Python has
    already cached the system temp directory does not move later temporary
    files. ``XDG_CACHE_HOME`` is the cache directory so libraries that follow
    the XDG layout do not write under the user profile on ``C:``.
    """

    temp.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    text = str(temp)
    os.environ["TMPDIR"] = text
    os.environ["TMP"] = text
    os.environ["TEMP"] = text
    os.environ["XDG_CACHE_HOME"] = str(cache)
    tempfile.tempdir = text


if __name__ == "__main__":
    raise SystemExit(main())
