"""Standalone entry point: ``python -m market_data``."""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from dk1_power.data.client import EnerginetClient, PageTrace
from market_data.ingest import fetch_pages, neighbour_settings, run_batches
from market_data.plan import PAGE_LIMIT, PriceBatch, planned_batches, quarter_batches
from market_data.plan import hourly_batches as hourly_plan
from market_data.store import NeighbourStore, default_root


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="market_data",
        description="Ingest neighbouring day-ahead prices for DK2, DE, NO2, SE3 and SE4.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan", help="Print the batch plan. No network.")
    ingest = sub.add_parser("ingest", help="Resume the historical download. Skips complete batches.")
    probe = sub.add_parser("probe", help="Download exactly one batch and stop.")
    for item in (ingest, probe):
        item.add_argument("--root", type=Path, default=default_root())
    probe.add_argument("--shape", choices=("hourly", "quarter"), default="hourly")
    args = parser.parse_args(argv)
    if args.command == "plan":
        return _plan()
    if args.command == "ingest":
        return _run(args.root, planned_batches())
    if args.command == "probe":
        batch = hourly_plan()[0] if args.shape == "hourly" else quarter_batches()[0]
        return _run(args.root, [batch], probe=True)
    return 2


def _plan() -> int:
    batches = planned_batches()
    oversized = 0
    for batch in batches:
        rows = batch.maximum_rows()
        if rows > PAGE_LIMIT:
            oversized += 1
        print(
            f"{batch.dataset} {batch.local_start.isoformat()} {batch.local_end.isoformat()} "
            f"{batch.resolution} zones={','.join(batch.zones)} max_rows={rows} page_limit={PAGE_LIMIT}"
        )
    print(f"batches={len(batches)} oversized={oversized}")
    return 1 if oversized else 0


def _run(root: Path, batches: list[PriceBatch], *, probe: bool = False) -> int:
    settings = neighbour_settings()
    with EnerginetClient(settings) as client, NeighbourStore(root) as store:

        def fetch(batch):
            pages = fetch_pages(client, batch, sleeper=time.sleep)
            traced = [_trace(page) for page in pages.pages]
            return pages.records, traced

        outcomes = run_batches(batches, store, fetch)
        if probe and outcomes and outcomes[0].status == "complete":
            _print_probe(store)
        failed = [item for item in outcomes if item.status == "failed"]
    return 1 if failed else 0


def _print_probe(store: NeighbourStore) -> None:
    row = store.con.execute(
        """
        SELECT COUNT(*),
               COUNT(*) FILTER (WHERE price_eur IS NULL),
               MIN(price_eur),
               MAX(price_eur),
               MIN(delivery_time_utc),
               MAX(delivery_time_utc)
        FROM native_price
        """
    ).fetchone()
    zones = store.con.execute("SELECT DISTINCT price_area FROM native_price ORDER BY 1").fetchall()
    print(
        "probe_rows={rows} null_eur={nulls} min_eur={low} max_eur={high} "
        "first_utc={first} last_utc={last} zones={zones}".format(
            rows=row[0],
            nulls=row[1],
            low=row[2],
            high=row[3],
            first=row[4],
            last=row[5],
            zones=",".join(str(item[0]) for item in zones),
        )
    )


def _trace(page: PageTrace) -> dict[str, int]:
    return {"offset": page.offset, "limit": page.limit, "returned": page.returned}
