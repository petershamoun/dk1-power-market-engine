"""Read the local DK1 warehouse and the neighbour-price store.

Neither file is required for the tests. A missing file is reported. It is
not replaced with a constructed history.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from market_data.plan import NEIGHBOUR_ZONES

DK1_DATABASE_NAME = "dk1.duckdb"
NEIGHBOUR_DATABASE_NAME = "neighbour_prices.duckdb"


class DatabaseUnavailable(FileNotFoundError):
    """The local price database is not on this machine."""


def load_dk1_hours(path: Path) -> pd.DataFrame:
    """Hourly DK1 EUR prices from ``price_hour_eur``."""

    if path.name == NEIGHBOUR_DATABASE_NAME:
        raise ValueError("refusing to read DK1 prices from the neighbour-price database")
    _require(path)
    frame = _read(
        path,
        """
        SELECT delivery_time_utc, price_area, price_eur, completeness, original_resolution, built_at
        FROM price_hour_eur
        WHERE price_area = 'DK1'
        ORDER BY delivery_time_utc
        """,
    )
    frame["unit"] = "EUR/MWh"
    return frame


def load_neighbour_hours(path: Path) -> pd.DataFrame:
    """Harmonised hourly neighbour prices from ``neighbour_hour_eur``."""

    if path.name == DK1_DATABASE_NAME:
        raise ValueError("refusing to read neighbour prices from the DK1 warehouse")
    _require(path)
    zones = ", ".join(f"'{zone}'" for zone in NEIGHBOUR_ZONES)
    frame = _read(
        path,
        f"""
        SELECT delivery_time_utc, price_area, price_eur, completeness, original_resolution, built_at
        FROM neighbour_hour_eur
        WHERE price_area IN ({zones})
        ORDER BY delivery_time_utc, price_area
        """,
    )
    frame["unit"] = "EUR/MWh"
    return frame


def _require(path: Path) -> None:
    if not path.is_file():
        raise DatabaseUnavailable(f"No empirical findings were computed. The database is not available at {path}.")


def _read(path: Path, sql: str) -> pd.DataFrame:
    connection = duckdb.connect(str(path), read_only=True)
    try:
        return connection.execute(sql).df()
    finally:
        connection.close()
