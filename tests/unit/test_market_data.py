"""Offline tests for neighbouring-price ingestion. No network."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from io import StringIO
from pathlib import Path
from urllib.parse import parse_qs

import duckdb
import httpx
import pytest

from dk1_power.config import Settings
from dk1_power.data.client import EnerginetClient
from dk1_power.data.timestamps import COPENHAGEN, expected_utc_interval_starts, local_window_to_utc
from dk1_power.forecasting.prices import reconstructed_auction_available_at
from market_data.aggregate import build_neighbour_hours
from market_data.availability import (
    latest_published_delivery_date,
    price_is_from_earlier_auction,
    usable_utc_lag,
)
from market_data.cli import main
from market_data.ingest import batch_id_for, fetch_pages, run_batch, run_batches
from market_data.plan import (
    DAYAHEAD_LOCAL_START,
    ELSPOT_LOCAL_END,
    EXCLUDED_ZONES,
    NEIGHBOUR_ZONES,
    PAGE_LIMIT,
    PERIOD_END,
    PERIOD_START,
    hourly_batches,
    planned_batches,
    quarter_batches,
)
from market_data.records import NativePrice
from market_data.store import NeighbourStore, SnapshotIntegrityError, _refuse_dk1_warehouse
from tests.fixtures.synthetic import local_text, utc_text

BUILT = datetime(2026, 12, 8, 12, tzinfo=UTC)
DK1_TABLES = {
    "elspot_hour",
    "dayahead_quarter",
    "settlement_hour",
    "forecast_hour",
    "price_hour_eur",
}


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Sleeper:
    def __init__(self, clock: Clock | None = None) -> None:
        self.clock = clock or Clock()
        self.slept: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.clock.now += seconds


class Script:
    def __init__(self, responses: list[httpx.Response | Exception]) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def json_response(payload: object, status: int = 200, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=payload, headers=headers)


def settings_for(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "page_limit": 2,
        "max_pages": 5,
        "min_interval_seconds": 0,
        "backoff_jitter_ratio": 0,
        "max_retry_seconds": 1,
        "max_attempts": 4,
        "read_timeout_seconds": 5,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def client_for(script: Script, settings: Settings, sleeper: Sleeper | None = None) -> EnerginetClient:
    clock = Clock()
    return EnerginetClient(
        settings,
        transport=httpx.MockTransport(script),
        sleeper=sleeper or Sleeper(clock),
        clock=clock,
    )


def record(dataset: str, instant: datetime, area: str, eur: float | None, dkk: float | None = 7.5) -> dict[str, object]:
    if dataset == "Elspotprices":
        return {
            "HourUTC": utc_text(instant),
            "HourDK": local_text(instant),
            "PriceArea": area,
            "SpotPriceEUR": eur,
            "SpotPriceDKK": None if eur is None else dkk,
        }
    return {
        "TimeUTC": utc_text(instant),
        "TimeDK": local_text(instant),
        "PriceArea": area,
        "DayAheadPriceEUR": eur,
        "DayAheadPriceDKK": None if eur is None else dkk,
    }


def day_records(
    dataset: str,
    local_day: date,
    zones: tuple[str, ...],
    *,
    eur: float = 10.0,
    drop: set[tuple[datetime, str]] | None = None,
    replace: dict[tuple[datetime, str], float | None] | None = None,
) -> list[dict[str, object]]:
    step = timedelta(hours=1) if dataset == "Elspotprices" else timedelta(minutes=15)
    skipped = drop or set()
    changed = replace or {}
    rows: list[dict[str, object]] = []
    for instant in expected_utc_interval_starts(local_day, step):
        for zone in zones:
            if (instant, zone) in skipped:
                continue
            price = changed.get((instant, zone), eur)
            rows.append(record(dataset, instant, zone, price))
    return rows


def page(records: list[dict[str, object]]) -> httpx.Response:
    return json_response({"records": records, "total": len(records), "limit": len(records)})


def test_plan_covers_the_period_without_dk1_or_nl() -> None:
    batches = planned_batches()
    assert batches[0].local_start == PERIOD_START
    assert batches[0].local_end == date(2020, 3, 1)
    assert batches[-1].local_end == PERIOD_END
    assert all(batch.maximum_rows() <= PAGE_LIMIT for batch in batches)
    assert all(set(batch.zones) == set(NEIGHBOUR_ZONES) for batch in batches)
    for batch in batches:
        payload = batch.filter_json()
        for zone in NEIGHBOUR_ZONES:
            assert zone in payload
        for excluded in EXCLUDED_ZONES:
            assert f'"{excluded}"' not in payload
    hourly = [batch for batch in batches if batch.dataset == "Elspotprices"]
    quarter = [batch for batch in batches if batch.dataset == "DayAheadPrices"]
    assert len(hourly) == 35
    assert hourly[-1].local_end == ELSPOT_LOCAL_END
    assert quarter[0].local_start == DAYAHEAD_LOCAL_START
    assert all(batch.local_end <= ELSPOT_LOCAL_END for batch in hourly)
    assert all(batch.local_start >= DAYAHEAD_LOCAL_START for batch in quarter)
    assert hourly[-1].local_end == quarter[0].local_start
    covered = hourly[0].local_start
    for batch in batches:
        assert batch.local_start == covered
        covered = batch.local_end
    assert covered == PERIOD_END


def test_two_month_and_fourteen_day_batches_fit_in_one_page() -> None:
    july = next(batch for batch in hourly_batches() if batch.local_start == date(2020, 7, 1))
    autumn = next(batch for batch in hourly_batches() if batch.local_start == date(2020, 9, 1))
    assert july.local_end == date(2020, 9, 1)
    assert july.maximum_rows() == 7440
    assert autumn.maximum_rows() == 7325
    first_quarter = quarter_batches()[0]
    assert first_quarter.local_end - first_quarter.local_start == timedelta(days=14)
    assert first_quarter.maximum_rows() == 6720
    dst_quarter = next(batch for batch in quarter_batches() if batch.local_start == date(2025, 10, 15))
    assert dst_quarter.local_end == date(2025, 10, 29)
    assert dst_quarter.maximum_rows() == 6740
    assert dst_quarter.maximum_rows() <= PAGE_LIMIT


def test_plan_command_reports_no_oversized_batch(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["plan"]) == 0
    output = capsys.readouterr().out
    assert "oversized=0" in output
    assert "Elspotprices" in output
    assert "DayAheadPrices" in output


def test_same_delivery_day_and_autumn_lag_are_rejected() -> None:
    origin = date(2026, 12, 8)
    assert latest_published_delivery_date(origin, time(11, 0)) == origin
    assert latest_published_delivery_date(origin, time(13, 5)) == origin
    assert latest_published_delivery_date(origin, time(17, 59)) == origin
    assert latest_published_delivery_date(origin, time(18, 0)) == date(2026, 12, 9)
    assert price_is_from_earlier_auction(origin, date(2026, 12, 9))
    assert not price_is_from_earlier_auction(date(2026, 12, 9), date(2026, 12, 9))
    winter_delivery = datetime(2026, 12, 9, 12, tzinfo=COPENHAGEN).astimezone(UTC)
    winter_known = reconstructed_auction_available_at(winter_delivery)
    assert winter_known.astimezone(COPENHAGEN) == datetime(2026, 12, 8, 18, tzinfo=COPENHAGEN)
    summer_delivery = datetime(2026, 6, 15, 12, tzinfo=COPENHAGEN).astimezone(UTC)
    summer_known = reconstructed_auction_available_at(summer_delivery)
    assert summer_known.astimezone(COPENHAGEN) == datetime(2026, 6, 14, 18, tzinfo=COPENHAGEN)
    origin_11 = datetime(2026, 12, 8, 11, tzinfo=COPENHAGEN).astimezone(UTC)
    assert winter_known > origin_11

    autumn_hours = expected_utc_interval_starts(date(2020, 10, 25), timedelta(hours=1))
    unsafe = [instant for instant in autumn_hours if usable_utc_lag(instant, hours=24) is None]
    assert len(autumn_hours) == 25
    assert unsafe == [autumn_hours[-1]]
    spring = expected_utc_interval_starts(date(2020, 3, 29), timedelta(hours=1))
    assert len(spring) == 23
    assert all(usable_utc_lag(instant, hours=24) is not None for instant in spring)
    ordinary = expected_utc_interval_starts(date(2026, 1, 14), timedelta(minutes=15))
    assert all(usable_utc_lag(instant, hours=24) is not None for instant in ordinary)
    quarter_dst = expected_utc_interval_starts(date(2025, 10, 26), timedelta(minutes=15))
    unsafe_quarters = [instant for instant in quarter_dst if usable_utc_lag(instant, hours=24) is None]
    assert len(quarter_dst) == 100
    assert unsafe_quarters == quarter_dst[-4:]


def test_hourly_mean_keeps_nulls_and_negative_prices() -> None:
    day = date(2026, 1, 14)
    hour = expected_utc_interval_starts(day, timedelta(hours=1))[0]
    quarters = [hour + timedelta(minutes=15 * step) for step in range(4)]
    native = [
        _native("DayAheadPrices", instant, "DE", price, "PT15M")
        for instant, price in zip(quarters, (-4.0, -2.0, 0.0, 2.0), strict=True)
    ]
    rows = build_neighbour_hours(
        native,
        dataset="DayAheadPrices",
        local_start=day,
        local_end=day + timedelta(days=1),
        zones=("DE",),
        built_at=BUILT,
    )
    by_hour = {row["hour_utc"]: row for row in rows}
    assert by_hour[hour]["price_eur"] == -1.0
    assert by_hour[hour]["completeness"] == "complete"
    later = hour + timedelta(hours=1)
    assert by_hour[later]["price_eur"] is None
    assert by_hour[later]["quality_flag"] == "missing_observation"
    partial = [
        _native("DayAheadPrices", quarters[index], "DK2", price, "PT15M")
        for index, price in enumerate((10.0, 20.0, 30.0))
    ]
    partial_rows = build_neighbour_hours(
        partial,
        dataset="DayAheadPrices",
        local_start=day,
        local_end=day + timedelta(days=1),
        zones=("DK2",),
        built_at=BUILT,
    )
    incomplete = next(row for row in partial_rows if row["hour_utc"] == hour)
    assert incomplete["price_eur"] is None
    assert incomplete["price_eur"] != 20.0
    assert "missing_quarters" in str(incomplete["quality_flag"])


def test_pagination_assembles_pages_and_keeps_the_five_zone_filter(tmp_path: Path) -> None:
    batch = hourly_batches()[0]
    first = day_records("Elspotprices", date(2020, 1, 1), ("DK2",))[:2]
    second = day_records("Elspotprices", date(2020, 1, 1), ("DE",))[:1]
    script = Script([page(first), page(second)])
    settings = settings_for()
    with client_for(script, settings) as client:
        result = fetch_pages(client, batch, sleeper=Sleeper(), attempts=1)
    assert [page_trace.offset for page_trace in result.pages] == [0, 2]
    assert len(result.records) == 3
    query = parse_qs(script.requests[0].url.query.decode())
    assert query["filter"] == ['{"PriceArea":["DK2","DE","NO2","SE3","SE4"]}']
    assert query["limit"] == ["2"]
    assert "DK1" not in query["filter"][0]
    assert '"NL"' not in query["filter"][0]
    store = NeighbourStore(tmp_path / "market_data")
    store.close()
    assert not (tmp_path / "market_data" / "dk1.duckdb").exists()


def test_rate_limit_waits_and_does_not_store_an_empty_series(tmp_path: Path) -> None:
    local_day = date(2020, 1, 15)
    batch_zones = ("DK2",)
    batch = _one_day("Elspotprices", local_day, batch_zones)
    instant = expected_utc_interval_starts(local_day, timedelta(hours=1))[0]
    script = Script(
        [
            json_response({"records": []}, status=429, headers={"Retry-After": "120"}),
            page([record("Elspotprices", instant, "DK2", -7.98)]),
        ]
    )
    sleeper = Sleeper()
    settings = settings_for(max_retry_seconds=1, page_limit=10)
    root = tmp_path / "market_data"
    with client_for(script, settings, sleeper) as client, NeighbourStore(root) as store:
        outcome = run_batch(batch, store, lambda item: _fetched(client, item, sleeper))
        assert outcome.status == "partial"
        assert 120.0 in sleeper.slept
        assert store.count("native_price") == 1
        price = store.con.execute("SELECT price_eur FROM native_price").fetchone()
        assert price is not None
        assert price[0] == -7.98
        zeros = store.con.execute("SELECT COUNT(*) FROM neighbour_hour_eur WHERE price_eur = 0").fetchone()
        assert zeros is not None
        assert zeros[0] == 0
        missing = store.con.execute(
            "SELECT missing_count, expected_count FROM coverage_day WHERE price_area = 'DK2'"
        ).fetchone()
        assert missing == (23, 24)


def test_failed_second_page_promotes_nothing(tmp_path: Path) -> None:
    local_day = date(2020, 2, 1)
    batch = _one_day("Elspotprices", local_day, ("DK2",))
    instants = expected_utc_interval_starts(local_day, timedelta(hours=1))
    script = Script(
        [
            page([record("Elspotprices", instants[0], "DK2", 1.0), record("Elspotprices", instants[1], "DK2", 2.0)]),
            json_response({"records": []}, status=500),
        ]
    )
    settings = settings_for(max_attempts=1, page_limit=2)
    root = tmp_path / "market_data"
    with client_for(script, settings) as client, NeighbourStore(root) as store:
        outcomes = run_batches([batch], store, lambda item: _fetched(client, item, Sleeper()))
        assert outcomes[0].status == "failed"
        assert store.count("native_price") == 0
        assert store.count("neighbour_hour_eur") == 0
        assert list(root.rglob("*.parquet")) == []


def test_resume_skips_a_complete_batch_and_retries_the_failed_one(tmp_path: Path) -> None:
    first_day = date(2020, 4, 1)
    second_day = date(2020, 4, 2)
    first = _one_day("Elspotprices", first_day, NEIGHBOUR_ZONES)
    second = _one_day("Elspotprices", second_day, NEIGHBOUR_ZONES)
    first_rows = day_records("Elspotprices", first_day, NEIGHBOUR_ZONES, eur=3.0)
    second_rows = day_records("Elspotprices", second_day, NEIGHBOUR_ZONES, eur=4.0)
    root = tmp_path / "market_data"
    settings = settings_for(page_limit=10_000, max_attempts=1)
    failure = Script([page(first_rows), json_response({"records": []}, status=400)])
    with client_for(failure, settings) as client, NeighbourStore(root) as store:
        outcomes = run_batches([first, second], store, lambda item: _fetched(client, item, Sleeper()))
        assert [item.status for item in outcomes] == ["complete", "failed"]
        assert len(failure.requests) == 2
    retry = Script([page(second_rows)])
    with client_for(retry, settings) as client, NeighbourStore(root) as store:
        outcomes = run_batches([first, second], store, lambda item: _fetched(client, item, Sleeper()))
        assert [item.status for item in outcomes] == ["complete", "complete"]
        assert len(retry.requests) == 1
        assert store.count("native_price") == 48 * 5


def test_second_run_is_idempotent_and_does_not_rewrite_the_snapshot(tmp_path: Path) -> None:
    local_day = date(2020, 5, 1)
    batch = _one_day("Elspotprices", local_day, NEIGHBOUR_ZONES)
    rows = day_records("Elspotprices", local_day, NEIGHBOUR_ZONES, eur=4.0)
    script = Script([page(rows)])
    root = tmp_path / "market_data"
    settings = settings_for(page_limit=10_000)
    with client_for(script, settings) as client, NeighbourStore(root) as store:
        assert run_batch(batch, store, lambda item: _fetched(client, item, Sleeper())).status == "complete"
        digest = _snapshot_digest(root)
        count = store.count("native_price")
    again = Script([page(day_records("Elspotprices", local_day, NEIGHBOUR_ZONES, eur=99.0))])
    with client_for(again, settings) as client, NeighbourStore(root) as store:
        assert run_batch(batch, store, lambda item: _fetched(client, item, Sleeper())).status == "complete"
        assert again.requests == []
        assert store.count("native_price") == count
        price = store.con.execute("SELECT MIN(price_eur), MAX(price_eur) FROM native_price").fetchone()
        assert price == (4.0, 4.0)
    assert _snapshot_digest(root) == digest


def test_dk1_and_rows_outside_the_window_are_rejected(tmp_path: Path) -> None:
    local_day = date(2020, 6, 1)
    batch = _one_day("Elspotprices", local_day, ("SE4",))
    instant = expected_utc_interval_starts(local_day, timedelta(hours=1))[0]
    dk1 = Script([page([record("Elspotprices", instant, "DK1", 40.0)])])
    root = tmp_path / "market_data"
    settings = settings_for(page_limit=10)
    with client_for(dk1, settings) as client, NeighbourStore(root) as store:
        outcomes = run_batches([batch], store, lambda item: _fetched(client, item, Sleeper()))
        assert outcomes[0].status == "failed"
        assert store.count("native_price") == 0
    start, _end = local_window_to_utc(local_day, local_day + timedelta(days=1))
    outside = Script([page([record("Elspotprices", start - timedelta(hours=1), "SE4", 5.0)])])
    with client_for(outside, settings) as client, NeighbourStore(root) as store:
        outcomes = run_batches([batch], store, lambda item: _fetched(client, item, Sleeper()))
        assert "outside" in outcomes[0].error
        assert list((root / "raw").rglob("*.parquet")) == []


def test_autumn_dst_coverage_preserves_both_local_hours_and_does_not_borrow_a_price(tmp_path: Path) -> None:
    local_day = date(2020, 10, 25)
    zones = ("DK2", "DE")
    batch = _one_day("Elspotprices", local_day, zones)
    instants = expected_utc_interval_starts(local_day, timedelta(hours=1))
    dropped = instants[10]
    rows = day_records(
        "Elspotprices",
        local_day,
        zones,
        eur=10.0,
        drop={(dropped, "DK2")},
        replace={(instants[-1], "DE"): -3.5},
    )
    root = tmp_path / "market_data"
    with NeighbourStore(root) as store:
        pages = [{"offset": 0, "limit": 10000, "returned": len(rows)}]
        run_batch(batch, store, lambda _item: (rows, pages))
        dk2 = store.con.execute(
            "SELECT expected_count, observed_count, missing_count FROM coverage_day WHERE price_area = 'DK2'"
        ).fetchone()
        de = store.con.execute(
            "SELECT expected_count, observed_count, null_price_count FROM coverage_day WHERE price_area = 'DE'"
        ).fetchone()
        assert dk2 == (25, 24, 1)
        assert de == (25, 25, 0)
        repeated = store.con.execute(
            "SELECT COUNT(*) FROM native_price WHERE price_area = 'DE' AND local_wall = '2020-10-25T02:00:00'"
        ).fetchone()
        assert repeated == (2,)
        missing_price = store.con.execute(
            "SELECT price_eur, quality_flag FROM neighbour_hour_eur WHERE price_area = 'DK2' AND hour_utc = ?",
            [dropped],
        ).fetchone()
        assert missing_price is not None
        assert missing_price[0] is None
        assert missing_price[1] == "missing_observation"
        negative = store.con.execute(
            "SELECT price_eur FROM neighbour_hour_eur WHERE price_area = 'DE' AND hour_utc = ?",
            [instants[-1]],
        ).fetchone()
        assert negative == (-3.5,)
        assert store.table_names().isdisjoint(DK1_TABLES)


def test_empty_response_is_not_complete_and_later_data_recovers(tmp_path: Path) -> None:
    local_day = date(2025, 10, 2)
    batch = _one_day("DayAheadPrices", local_day, NEIGHBOUR_ZONES)
    full = day_records("DayAheadPrices", local_day, NEIGHBOUR_ZONES, eur=12.5)
    root = tmp_path / "market_data"
    calls = {"n": 0}

    def fetch(_item: object) -> tuple[list[dict[str, object]], list[dict[str, int]]]:
        calls["n"] += 1
        if calls["n"] == 1:
            return [], []
        return full, []

    with NeighbourStore(root) as store:
        first = run_batch(batch, store, fetch)
        assert first.status == "partial"
        assert "empty" in first.error
        assert store.is_complete(first.logical_id) is False
        assert store.count("native_price") == 0
        zeros = store.con.execute("SELECT COUNT(*) FROM neighbour_hour_eur WHERE price_eur = 0").fetchone()
        assert zeros == (0,)
        second = run_batch(batch, store, fetch)
        assert second.status == "complete"
        assert store.count("native_price") == 96 * 5
        third = run_batch(batch, store, fetch)
        assert third.status == "complete"
        assert calls["n"] == 2
    assert len(list(root.rglob("*.parquet"))) == 2


def test_existing_dk1_warehouse_is_not_opened(tmp_path: Path) -> None:
    warehouse = tmp_path / "data" / "warehouse" / "dk1.duckdb"
    warehouse.parent.mkdir(parents=True)
    connection = duckdb.connect(str(warehouse))
    connection.execute("CREATE TABLE elspot_hour (hour_utc TIMESTAMP, price_area VARCHAR, spot_price_eur DOUBLE)")
    connection.execute("INSERT INTO elspot_hour VALUES ('2020-01-01 00:00:00', 'DK1', 12.5)")
    connection.execute("CREATE TABLE price_hour_eur (hour_utc TIMESTAMP, price_area VARCHAR)")
    connection.execute("INSERT INTO price_hour_eur VALUES ('2020-01-01 00:00:00', 'DK1')")
    connection.execute("CREATE TABLE settlement_hour (hour_utc TIMESTAMP)")
    connection.execute("INSERT INTO settlement_hour VALUES ('2020-01-01 00:00:00')")
    connection.execute("CREATE TABLE dayahead_quarter (time_utc TIMESTAMP)")
    connection.execute("INSERT INTO dayahead_quarter VALUES ('2025-10-01 00:00:00')")
    connection.execute("CREATE TABLE forecast_hour (hour_utc TIMESTAMP)")
    connection.execute("INSERT INTO forecast_hour VALUES ('2020-01-01 00:00:00')")
    connection.close()
    before = warehouse.read_bytes()
    batch = _one_day("Elspotprices", date(2020, 1, 2), ("DK2",))
    rows = day_records("Elspotprices", batch.local_start, ("DK2",))[:1]
    with NeighbourStore(tmp_path / "data" / "market_data") as store:
        run_batch(batch, store, lambda _item: (rows, []))
        assert store.table_names().isdisjoint(DK1_TABLES)
    assert warehouse.read_bytes() == before
    check = duckdb.connect(str(warehouse))
    counts = {
        "elspot_hour": check.execute("SELECT COUNT(*), MIN(price_area) FROM elspot_hour").fetchone(),
        "price_hour_eur": check.execute("SELECT COUNT(*) FROM price_hour_eur").fetchone(),
        "settlement_hour": check.execute("SELECT COUNT(*) FROM settlement_hour").fetchone(),
        "dayahead_quarter": check.execute("SELECT COUNT(*) FROM dayahead_quarter").fetchone(),
        "forecast_hour": check.execute("SELECT COUNT(*) FROM forecast_hour").fetchone(),
    }
    check.close()
    assert counts["elspot_hour"] == (1, "DK1")
    assert counts["price_hour_eur"] == (1,)
    assert counts["settlement_hour"] == (1,)
    assert counts["dayahead_quarter"] == (1,)
    assert counts["forecast_hour"] == (1,)
    with pytest.raises(ValueError, match="DK1"):
        _refuse_dk1_warehouse(warehouse)


def test_partial_attempt_does_not_erase_valid_prices_and_can_recover(tmp_path: Path) -> None:
    local_day = date(2020, 8, 1)
    batch = _one_day("Elspotprices", local_day, NEIGHBOUR_ZONES)
    dk2 = day_records("Elspotprices", local_day, ("DK2",), eur=10.0)
    later_partial = day_records("Elspotprices", local_day, ("DK2", "DE"), eur=99.0)
    full = day_records("Elspotprices", local_day, NEIGHBOUR_ZONES, eur=7.0)
    payloads = [dk2, [], later_partial, full]
    calls: list[int] = []

    def fetch(_item: object) -> tuple[list[dict[str, object]], list[dict[str, int]]]:
        calls.append(1)
        return payloads[len(calls) - 1], []

    root = tmp_path / "market_data"
    with NeighbourStore(root) as store:
        assert run_batch(batch, store, fetch).status == "partial"
        assert _zone_price(store, "DK2") == 10.0
        assert run_batch(batch, store, fetch).status == "partial"
        assert _zone_price(store, "DK2") == 10.0
        assert store.con.execute("SELECT COUNT(*) FROM native_price WHERE price_area = 'DK2'").fetchone() == (24,)
        assert run_batch(batch, store, fetch).status == "partial"
        assert _zone_price(store, "DK2") == 10.0
        assert _zone_price(store, "DE") == 99.0
        assert run_batch(batch, store, fetch).status == "complete"
        assert _zone_price(store, "DK2") == 10.0
        assert _zone_price(store, "DE") == 99.0
        assert _zone_price(store, "NO2") == 7.0
        assert store.con.execute("SELECT COUNT(DISTINCT price_area) FROM native_price").fetchone() == (5,)
        assert run_batch(batch, store, fetch).status == "complete"
        assert len(calls) == 4
    assert len(list(root.rglob("*.parquet"))) == 4


def test_checksum_mismatch_is_rejected_and_the_original_file_remains(tmp_path: Path) -> None:
    local_day = date(2020, 8, 2)
    batch = _one_day("Elspotprices", local_day, NEIGHBOUR_ZONES)
    root = tmp_path / "market_data"
    with NeighbourStore(root) as store:
        snapshot = store.write_snapshot(
            batch,
            batch_id_for(batch),
            [record("Elspotprices", expected_utc_interval_starts(local_day, timedelta(hours=1))[0], "DK2", 1.0)],
            [],
            request_started_at=datetime(2026, 12, 8, 10, tzinfo=UTC),
            retrieved_at=datetime(2026, 12, 8, 10, 1, tzinfo=UTC),
            request={},
        )
        damaged = snapshot.path.read_bytes()
        snapshot.path.write_bytes(damaged[:-1] + bytes([damaged[-1] ^ 0xFF]))
        with pytest.raises(SnapshotIntegrityError, match="left in place"):
            store.verify_snapshot(batch_id_for(batch), snapshot.snapshot_id)
        assert snapshot.path.read_bytes() != damaged
        assert snapshot.manifest_path.exists()
        full = day_records("Elspotprices", local_day, NEIGHBOUR_ZONES, eur=5.0)
        result = run_batch(batch, store, lambda _item: (full, []))
        assert result.status == "complete"
        assert snapshot.path.exists()
        assert (store.attempt_dir(batch_id_for(batch)) / "a0002.parquet").exists()


def test_unrecorded_snapshot_is_reused_without_another_download(tmp_path: Path) -> None:
    local_day = date(2020, 8, 6)
    batch = _one_day("Elspotprices", local_day, NEIGHBOUR_ZONES)
    rows = day_records("Elspotprices", local_day, NEIGHBOUR_ZONES, eur=4.0)
    root = tmp_path / "market_data"

    def fetch(_item: object) -> tuple[list[dict[str, object]], list[dict[str, int]]]:
        raise AssertionError("an unrecorded snapshot must be reused")

    with NeighbourStore(root) as store:
        store.write_snapshot(
            batch,
            batch_id_for(batch),
            rows,
            [],
            request_started_at=datetime(2026, 12, 8, 10, tzinfo=UTC),
            retrieved_at=datetime(2026, 12, 8, 10, 4, tzinfo=UTC),
            request={},
        )
        result = run_batch(batch, store, fetch)
        assert result.status == "complete"
        assert store.count("native_price") == 24 * 5
        assert len(list(root.rglob("*.parquet"))) == 1


def test_interrupted_snapshot_files_are_not_completed_retrievals(tmp_path: Path) -> None:
    local_day = date(2020, 8, 3)
    batch = _one_day("Elspotprices", local_day, NEIGHBOUR_ZONES)
    root = tmp_path / "market_data"
    with NeighbourStore(root) as store:
        logical = batch_id_for(batch)
        directory = store.attempt_dir(logical)
        directory.mkdir(parents=True)
        (directory / "a0001.parquet.partial").write_bytes(b"partial")
        (directory / "a0002.parquet").write_bytes(b"orphan")
        rows = day_records("Elspotprices", local_day, NEIGHBOUR_ZONES, eur=6.0)
        assert run_batch(batch, store, lambda _item: (rows, [])).status == "complete"
        assert (directory / "a0001.parquet.partial").read_bytes() == b"partial"
        assert (directory / "a0002.parquet").read_bytes() == b"orphan"
        assert not (directory / "a0002.manifest.json").exists()
        assert (directory / "a0003.parquet").exists()
        assert (directory / "a0003.manifest.json").exists()


def test_retrieved_at_is_after_the_response(tmp_path: Path) -> None:
    local_day = date(2020, 8, 4)
    batch = _one_day("Elspotprices", local_day, ("DK2",))
    stamps = [datetime(2026, 12, 8, 10, tzinfo=UTC), datetime(2026, 12, 8, 10, 5, tzinfo=UTC)]

    def clock() -> datetime:
        return stamps.pop(0)

    rows = day_records("Elspotprices", local_day, ("DK2",), eur=8.0)
    root = tmp_path / "market_data"
    with NeighbourStore(root) as store:
        result = run_batch(batch, store, lambda _item: (rows, []), clock=clock)
        assert result.status == "partial"
        manifest = json.loads(next(root.rglob("*.manifest.json")).read_text(encoding="utf-8"))
        assert manifest["request_started_at"] == "2026-12-08T10:00:00+00:00"
        assert manifest["retrieved_at"] == "2026-12-08T10:05:00+00:00"


def test_progress_is_flushed_after_each_batch(tmp_path: Path) -> None:
    local_day = date(2020, 8, 5)
    batch = _one_day("Elspotprices", local_day, NEIGHBOUR_ZONES)
    rows = day_records("Elspotprices", local_day, NEIGHBOUR_ZONES, eur=1.5)
    stream = _FlushStream()
    with NeighbourStore(tmp_path / "market_data") as store:
        run_batches([batch], store, lambda _item: (rows, []), progress=stream)
    text = stream.getvalue()
    assert "batch 1/1 Elspotprices 2020-08-05 2020-08-06 " in text
    assert "observed=120 expected=120 missing=0 nulls=0 status=complete" in text
    assert stream.flushed >= 1


class _FlushStream(StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.flushed = 0

    def flush(self) -> None:
        self.flushed += 1
        super().flush()


def _zone_price(store: NeighbourStore, zone: str) -> float:
    row = store.con.execute(
        "SELECT MIN(price_eur), MAX(price_eur) FROM native_price WHERE price_area = ?",
        [zone],
    ).fetchone()
    assert row is not None
    assert row[0] == row[1]
    return float(row[0])


def _one_day(dataset: str, local_day: date, zones: tuple[str, ...]):
    resolution = "PT1H" if dataset == "Elspotprices" else "PT15M"
    from market_data.plan import PriceBatch

    return PriceBatch(dataset, local_day, local_day + timedelta(days=1), resolution, zones)


def _fetched(client: EnerginetClient, batch, sleeper: Sleeper):
    result = fetch_pages(client, batch, sleeper=sleeper, attempts=2)
    traced = [{"offset": page.offset, "limit": page.limit, "returned": page.returned} for page in result.pages]
    return result.records, traced


def _native(dataset: str, instant: datetime, area: str, price: float | None, resolution: str) -> NativePrice:
    return NativePrice(instant, local_text(instant), area, price, None, dataset, resolution)


def _snapshot_digest(root: Path) -> str:
    files = sorted(root.rglob("*.parquet"))
    assert len(files) == 1
    return hashlib.sha256(files[0].read_bytes()).hexdigest()
