"""Runtime configuration for local paths, pacing, and accounting tolerance."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Observed maximum absolute gross-consumption gap on the Phase 1A windows
# was 0.000229 MWh. The default tolerance sits above that gap and above
# ordinary float accumulation across the addends. It is not the 1e-6
# forecast-reconciliation tolerance.
DEFAULT_ACCOUNTING_TOLERANCE_MWH = 0.001
# One Danish local leap-year span. A longer chunk is rejected so a single
# command cannot silently become an open-ended download.
MAX_CHUNK_DAYS = 366

DEFAULT_BASE_URL = "https://api.energidataservice.dk"
PRICE_AREA = "DK1"


@dataclass(frozen=True)
class Settings:
    """Local warehouse settings. Nothing here opens a network connection."""

    base_url: str = DEFAULT_BASE_URL
    data_dir: Path = Path("data")
    price_area: str = PRICE_AREA
    page_limit: int = 500
    max_pages: int = 100
    chunk_days: int = 7
    min_interval_seconds: float = 2.0
    connect_timeout_seconds: float = 10.0
    read_timeout_seconds: float = 60.0
    max_attempts: int = 4
    max_retry_seconds: float = 90.0
    backoff_base_seconds: float = 0.5
    backoff_max_seconds: float = 8.0
    backoff_jitter_ratio: float = 0.2
    accounting_tolerance_mwh: float = DEFAULT_ACCOUNTING_TOLERANCE_MWH
    settlement_incremental_days: int = 21
    price_incremental_days: int = 3
    forecast_incremental_days: int = 3
    revision_months: int = 6

    def __post_init__(self) -> None:
        if self.page_limit <= 0:
            raise ValueError("page_limit must be positive; limit=0 is not used")
        if self.max_pages <= 0:
            raise ValueError("max_pages must be positive")
        if not isinstance(self.chunk_days, int) or isinstance(self.chunk_days, bool):
            raise ValueError("chunk_days must be an integer")
        if self.chunk_days < 1 or self.chunk_days > MAX_CHUNK_DAYS:
            raise ValueError(
                f"chunk_days must be from 1 through {MAX_CHUNK_DAYS}. "
                "The default 7 is the ordinary request. 92 holds a calendar quarter "
                "and 366 holds one local year, including a leap year."
            )
        if self.accounting_tolerance_mwh < 0:
            raise ValueError("accounting_tolerance_mwh must be non-negative")
        if self.max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        if self.max_retry_seconds <= 0:
            raise ValueError("max_retry_seconds must be positive")

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "processed"

    @property
    def warehouse_path(self) -> Path:
        return self.data_dir / "warehouse" / "dk1.duckdb"

    @classmethod
    def from_env(cls, *, data_dir: Path | None = None) -> Settings:
        raw_dir = data_dir if data_dir is not None else _env_path("DK1_DATA_DIR")
        tolerance = os.environ.get("DK1_ACCOUNTING_TOLERANCE_MWH")
        page_limit = os.environ.get("DK1_PAGE_LIMIT")
        chunk_days = os.environ.get("DK1_CHUNK_DAYS")
        interval = os.environ.get("DK1_MIN_INTERVAL_SECONDS")
        kwargs: dict[str, object] = {}
        if raw_dir is not None:
            kwargs["data_dir"] = raw_dir
        base_url = os.environ.get("DK1_BASE_URL")
        if base_url:
            kwargs["base_url"] = base_url
        if tolerance:
            kwargs["accounting_tolerance_mwh"] = float(tolerance)
        if page_limit:
            kwargs["page_limit"] = int(page_limit)
        if chunk_days:
            kwargs["chunk_days"] = int(chunk_days)
        if interval:
            kwargs["min_interval_seconds"] = float(interval)
        return cls(**kwargs)  # type: ignore[arg-type]


def _env_path(name: str) -> Path | None:
    value = os.environ.get(name)
    if not value:
        return None
    return Path(value)
