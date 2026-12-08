"""Read the local warehouse for research. No network and no writes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pandas as pd

from dk1_power.config import Settings
from dk1_power.data.errors import StaleAnalyticalDataError
from dk1_power.data.storage import Warehouse, ensure_utc
from dk1_power.data.transforms import DERIVED_PRICE, DERIVED_SETTLEMENT, analytical_freshness
from dk1_power.research.panel import build_hourly_panel, build_price_panel


@dataclass(frozen=True)
class ResearchExtract:
    panel: pd.DataFrame
    prices: pd.DataFrame
    quarters: list[dict[str, Any]]
    issues: list[dict[str, Any]]
    runs: list[dict[str, Any]]
    freshness: dict[str, str]
    retrieved_at_max: datetime | None


def load_extract(settings: Settings | None = None) -> ResearchExtract:
    """Load settlement, derived prices, and quarter-hour prices.

    Refuses a warehouse whose derived tables are missing or stale. Does not
    create a database file when none exists.
    """

    resolved = settings if settings is not None else Settings.from_env()
    path = resolved.warehouse_path
    if not path.exists():
        raise FileNotFoundError(
            f"No warehouse at {path}. Run dk1 ingest and dk1 transform before the research scripts. "
            "Empirical charts are not produced from an empty warehouse."
        )
    with Warehouse(resolved) as warehouse:
        freshness = analytical_freshness(warehouse)
        for name in (DERIVED_PRICE, DERIVED_SETTLEMENT):
            if freshness.get(name) != "current":
                raise StaleAnalyticalDataError(name, freshness.get(name, "missing"))
        settlement = warehouse.fetch_all("settlement_hour")
        prices = warehouse.fetch_all("price_hour_eur")
        quarters = warehouse.fetch_all("dayahead_quarter")
        issues = warehouse.fetch_all("data_quality_issues")
        runs = warehouse.fetch_all("ingestion_runs")
    retrieved = [ensure_utc(row["retrieved_at"]) for row in settlement + prices + quarters if row.get("retrieved_at")]
    return ResearchExtract(
        panel=build_hourly_panel(settlement, prices),
        prices=build_price_panel(prices),
        quarters=quarters,
        issues=issues,
        runs=runs,
        freshness=freshness,
        retrieved_at_max=max(retrieved) if retrieved else None,
    )
