"""Command-line interface for inspection, ingestion, and local warehouse tasks.

Date arguments are Danish local calendar days. ``--start`` is inclusive and
``--end`` is exclusive. The process does not open a network connection for
``transform``, ``validate``, ``status``, or ``rebuild``.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

from dk1_power import __version__
from dk1_power.config import Settings
from dk1_power.data.client import EnerginetClient
from dk1_power.data.ingestion import ingest_dataset, plan_window
from dk1_power.data.metadata import check_metadata, check_records
from dk1_power.data.quality import run_validation
from dk1_power.data.schemas import DATASETS
from dk1_power.data.storage import Warehouse
from dk1_power.data.timestamps import COPENHAGEN
from dk1_power.data.transforms import analytical_freshness, run_transform

# Blocking data-quality errors. Warnings and informational issues stay on stdout
# and do not change this code.
BLOCKING_VALIDATION_EXIT = 1

_DATE_HELP = (
    "Danish local calendar day (YYYY-MM-DD, Europe/Copenhagen). "
    "--start is inclusive and --end is exclusive. "
    "Example: --start 2025-09-29 --end 2025-10-01 requests 29 and 30 September."
)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging()
    try:
        return int(args.func(args))
    except BrokenPipeError:
        return 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dk1",
        description=(
            "DK1 Power Market Engine data foundation. "
            "Phase 1B ingests Energinet observations into a local DuckDB warehouse. "
            "Forecasting is not implemented."
        ),
    )
    parser.add_argument("--version", action="version", version=f"dk1 {__version__}")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Local data directory (default: ./data or DK1_DATA_DIR).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    inspect = sub.add_parser("inspect", help="Fetch metadata and five DK1 records.")
    inspect.add_argument("--dataset", required=True, choices=tuple(DATASETS))
    inspect.set_defaults(func=cmd_inspect)

    ingest = sub.add_parser(
        "ingest",
        help=(
            "Download a bounded Danish-local window into the raw store and warehouse. "
            "Exit 0 when required coverage is complete or nothing was required. "
            "Exit 5 when required historical intervals are missing; valid rows stay promoted "
            "with status partial. Publication delays and periods outside the verified lifetime "
            "are not failures. Exit 4 is permanent HTTP, JSON, or schema. Exit 3 is incomplete. "
            "Exit 1 is transient failure or a promotion that did not commit."
        ),
    )
    ingest.add_argument("--dataset", required=True, choices=tuple(DATASETS))
    ingest.add_argument("--start", type=_parse_date, help=_DATE_HELP)
    ingest.add_argument("--end", type=_parse_date, help=_DATE_HELP)
    ingest.add_argument(
        "--incremental",
        action="store_true",
        help=(
            "Routine update. Settlement looks back 21 Danish local days and stops "
            "before the current local date. Day-ahead prices and forecasts look back "
            "3 days and include the next delivery day. Elspotprices is not polled."
        ),
    )
    ingest.add_argument(
        "--refresh-days",
        type=int,
        help="Re-download a recent historical window of this many Danish local days.",
    )
    ingest.add_argument(
        "--revision-months",
        type=int,
        help=(
            "Settlement only. Longer revision refresh, distinct from the routine "
            "incremental window. The audit recommends about six months."
        ),
    )
    ingest.add_argument(
        "--force",
        action="store_true",
        help="Download Elspotprices again even when the window was already validated.",
    )
    ingest.set_defaults(func=cmd_ingest)

    transform = sub.add_parser(
        "transform",
        help="Build hourly EUR prices and settlement diagnostics from local tables.",
    )
    transform.add_argument(
        "--accounting-tolerance",
        type=float,
        default=None,
        help="Source-accounting tolerance in MWh. Default 0.001. Not the 1e-6 forecast tolerance.",
    )
    transform.set_defaults(func=cmd_transform)

    validate = sub.add_parser(
        "validate",
        help=(
            "Run local data-quality checks. No network. "
            "Exit 0 when every issue is a warning or informational. "
            "Exit 1 when a blocking error is present."
        ),
    )
    validate.set_defaults(func=cmd_validate)

    status = sub.add_parser("status", help="Print warehouse counts and recent runs. No network.")
    status.set_defaults(func=cmd_status)

    rebuild = sub.add_parser(
        "rebuild",
        help=(
            "Rebuild analytical tables from local raw snapshots, restore coverage windows "
            "from those manifests, then transform and validate. Does not delete raw snapshots. "
            "A warehouse file from the previous schema must be moved aside first."
        ),
    )
    rebuild.add_argument("--dataset", choices=tuple(DATASETS), help="Rebuild one dataset. Default: all.")
    rebuild.add_argument("--accounting-tolerance", type=float, default=None)
    rebuild.set_defaults(func=cmd_rebuild)
    return parser


def cmd_inspect(args: argparse.Namespace) -> int:
    settings = _settings(args)
    spec = DATASETS[args.dataset]
    with EnerginetClient(settings) as client:
        payload = client.get_metadata(spec.name)
        checked = check_metadata(spec, payload)
        sample = client.get_json(
            f"/dataset/{spec.name}",
            {
                "filter": '{"PriceArea":["DK1"]}',
                "sort": f"{spec.utc_field} desc",
                "limit": 5,
                "offset": 0,
            },
        )
    records = sample.get("records")
    if not isinstance(records, list):
        print("Schema check failed: response has no records array.", file=sys.stderr)
        return 4
    try:
        unexpected = check_records(spec, records, extra_columns=checked.extra_columns)
    except Exception as exc:
        print(f"Schema check failed: {exc}", file=sys.stderr)
        return 4
    print(f"dataset: {spec.name}")
    print(f"metadata_hash: {checked.metadata_hash}")
    print(f"last_metadata_update: {checked.last_metadata_update}")
    print(f"primary_key: {', '.join(checked.primary_key)}")
    print(f"required_columns: {len(spec.required_columns)}")
    print(f"extra_columns: {', '.join(checked.extra_columns) if checked.extra_columns else '(none)'}")
    print(f"sample_records: {len(records)}")
    print(f"sample_unexpected_columns: {', '.join(unexpected) if unexpected else '(none)'}")
    print("schema_check: compatible")
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    mode, error = _ingest_mode(args)
    if error:
        print(error, file=sys.stderr)
        return 2
    settings = _settings(args)
    spec = DATASETS[args.dataset]
    today = datetime.now(COPENHAGEN).date()
    try:
        planned = plan_window(
            spec,
            mode=mode,
            today=today,
            start=args.start,
            end=args.end,
            refresh_days=args.refresh_days,
            revision_months=args.revision_months,
            settings=settings,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    with Warehouse(settings) as warehouse:
        if not isinstance(planned, tuple):
            print(_format_summary(planned))
            return planned.exit_code
        start, end = planned
        with EnerginetClient(settings) as client:
            summary = ingest_dataset(
                settings=settings,
                warehouse=warehouse,
                client=client,
                spec=spec,
                mode=mode,
                start=start,
                end=end,
                force=args.force,
            )
    print(_format_summary(summary))
    return summary.exit_code


def cmd_transform(args: argparse.Namespace) -> int:
    settings = _settings(args, tolerance=args.accounting_tolerance)
    with Warehouse(settings) as warehouse:
        counts = run_transform(warehouse, settings, built_at=datetime.now(UTC))
    print("transform: complete")
    print("network: not used")
    for key, value in counts.items():
        print(f"{key}: {value}")
    print("note: hourly means from DayAheadPrices are time averages, not volume-weighted prices.")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    settings = _settings(args)
    with Warehouse(settings) as warehouse:
        issues = run_validation(warehouse, detected_at=datetime.now(UTC))
    counts = Counter(issue.severity for issue in issues)
    print("validate: complete")
    print("network: not used")
    print(f"issues: {len(issues)}")
    for severity in ("error", "warning", "info"):
        print(f"{severity}: {counts.get(severity, 0)}")
    kinds = Counter(issue.issue_type for issue in issues)
    for name, count in sorted(kinds.items()):
        print(f"type.{name}: {count}")
    blocking = counts.get("error", 0)
    print(f"blocking_errors: {blocking}")
    if blocking:
        print("validate: blocking errors are present", file=sys.stderr)
        return BLOCKING_VALIDATION_EXIT
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    settings = _settings(args)
    with Warehouse(settings) as warehouse:
        counts = warehouse.table_counts()
        runs = warehouse.recent_runs(5)
        prices = warehouse.fetch_all("price_hour_eur")
        settlement = warehouse.fetch_all("settlement_hour")
        freshness = analytical_freshness(warehouse)
    print(f"data_dir: {settings.data_dir}")
    print(f"warehouse: {settings.warehouse_path}")
    print("network: not used")
    for name, count in counts.items():
        print(f"table.{name}: {count}")
    for name, state in sorted(freshness.items()):
        print(f"derived.{name}: {state}")
    completeness = Counter(row.get("completeness") for row in prices)
    for name, count in sorted(completeness.items()):
        print(f"price_completeness.{name}: {count}")
    accounting = Counter(row.get("derived_accounting_status") or "not_transformed" for row in settlement)
    for name, count in sorted(accounting.items()):
        print(f"accounting.{name}: {count}")
    if not runs:
        print("recent_runs: (none)")
    for run in runs:
        print(
            "run: "
            f"{run['dataset']} {run['mode']} {run['status']} "
            f"records={run['record_count']} promoted={run['promoted']}"
        )
    return 0


def cmd_rebuild(args: argparse.Namespace) -> int:
    settings = _settings(args, tolerance=args.accounting_tolerance)
    names = [args.dataset] if args.dataset else list(DATASETS)
    with Warehouse(settings) as warehouse:
        for name in names:
            count = warehouse.rebuild_dataset(name)
            print(f"rebuilt {name}: {count}")
        counts = run_transform(warehouse, settings, built_at=datetime.now(UTC))
        issues = run_validation(warehouse, detected_at=datetime.now(UTC))
    blocking = sum(1 for issue in issues if issue.severity == "error")
    print("rebuild: complete")
    print("network: not used")
    print(json.dumps({"transform": counts, "quality_issues": len(issues), "blocking_errors": blocking}, sort_keys=True))
    if blocking:
        return BLOCKING_VALIDATION_EXIT
    return 0


def _ingest_mode(args: argparse.Namespace) -> tuple[str, str | None]:
    selected = [
        args.start is not None or args.end is not None,
        args.incremental,
        args.refresh_days is not None,
        args.revision_months is not None,
    ]
    if sum(selected) != 1:
        return "", (
            "Choose one ingestion mode: --start with --end, --incremental, --refresh-days, or --revision-months."
        )
    if args.start is not None or args.end is not None:
        if args.start is None or args.end is None:
            return "", "Historical ingestion requires both --start and --end. " + _DATE_HELP
        if args.start >= args.end:
            return "", "--end must be after --start. Both are Danish local dates and end is exclusive."
        return "historical", None
    if args.incremental:
        return "incremental", None
    if args.refresh_days is not None:
        if args.refresh_days <= 0:
            return "", "--refresh-days must be positive."
        return "refresh", None
    if args.revision_months is not None:
        if args.dataset != "ProductionConsumptionSettlement":
            return "", "--revision-months applies only to ProductionConsumptionSettlement."
        if args.revision_months <= 0:
            return "", "--revision-months must be positive."
        return "revision", None
    return "", "No ingestion mode was selected."


def _settings(args: argparse.Namespace, tolerance: float | None = None) -> Settings:
    settings = Settings.from_env(data_dir=args.data_dir)
    if tolerance is None:
        return settings
    return Settings(
        base_url=settings.base_url,
        data_dir=settings.data_dir,
        price_area=settings.price_area,
        page_limit=settings.page_limit,
        max_pages=settings.max_pages,
        chunk_days=settings.chunk_days,
        min_interval_seconds=settings.min_interval_seconds,
        connect_timeout_seconds=settings.connect_timeout_seconds,
        read_timeout_seconds=settings.read_timeout_seconds,
        max_attempts=settings.max_attempts,
        max_retry_seconds=settings.max_retry_seconds,
        backoff_base_seconds=settings.backoff_base_seconds,
        backoff_max_seconds=settings.backoff_max_seconds,
        backoff_jitter_ratio=settings.backoff_jitter_ratio,
        accounting_tolerance_mwh=tolerance,
        settlement_incremental_days=settings.settlement_incremental_days,
        price_incremental_days=settings.price_incremental_days,
        forecast_incremental_days=settings.forecast_incremental_days,
        revision_months=settings.revision_months,
    )


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(_DATE_HELP) from exc


def _format_summary(summary: object) -> str:
    payload = summary.model_dump(mode="json")  # type: ignore[attr-defined]
    lines = [f"{key}: {payload[key]}" for key in payload]
    return "\n".join(lines)


def _configure_logging() -> None:
    if logging.getLogger().handlers:
        return

    class _Formatter(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            message = super().format(record)
            event = getattr(record, "dk1_event", None)
            if event is None:
                return message
            return message + " " + json.dumps(event, sort_keys=True, default=str)

    handler = logging.StreamHandler()
    handler.setFormatter(_Formatter("%(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


if __name__ == "__main__":
    raise SystemExit(main())
