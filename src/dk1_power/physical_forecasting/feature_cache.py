"""Cache of reduced hourly weather features.

The cache stores one delivery day of hourly features and that day's
diagnostic counts. It does not store the 270-cell snapshot. A cached day is
used only when the feature code version and the stored snapshot's provenance
still match the weather index, and the snapshot file still has that checksum.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd

from dk1_power.physical_forecasting.diagnostics import WeatherTally
from dk1_power.weather_data.store import StoredRun, WeatherLayout, verify_snapshot

FEATURE_CACHE_VERSION = "phase2c-features-1"


def load_cached_day(
    cache_dir: Path,
    day: date,
    record: StoredRun,
    layout: WeatherLayout,
) -> tuple[pd.DataFrame, WeatherTally] | None:
    """Return a cached day, or None when the provenance does not match."""

    folder = cache_dir / day.isoformat()
    provenance_path = folder / "provenance.json"
    features_path = folder / "features.parquet"
    counts_path = folder / "counts.npz"
    if not provenance_path.exists() or not features_path.exists() or not counts_path.exists():
        return None
    payload = json.loads(provenance_path.read_text(encoding="utf-8"))
    if not _matches(payload, record):
        return None
    verify_snapshot(layout, record)
    frame = pd.read_parquet(features_path)
    return frame, WeatherTally.load_counts(counts_path)


def store_cached_day(
    cache_dir: Path,
    day: date,
    record: StoredRun,
    frame: pd.DataFrame,
    tally: WeatherTally,
) -> None:
    """Write features, counts, then provenance. A partial write is not a hit."""

    folder = cache_dir / day.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(folder / "features.parquet", index=False)
    tally.save_counts(folder / "counts.npz")
    payload = {
        "feature_cache_version": FEATURE_CACHE_VERSION,
        "delivery_local_date": day.isoformat(),
        "init_time_utc": record.init_time_utc,
        "archive_snapshot_id": record.archive_snapshot_id,
        "sha256": record.sha256,
        "source_incomplete": bool(record.source_incomplete),
        "nbytes": int(record.nbytes),
    }
    (folder / "provenance.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _matches(payload: dict[str, object], record: StoredRun) -> bool:
    return (
        payload.get("feature_cache_version") == FEATURE_CACHE_VERSION
        and payload.get("init_time_utc") == record.init_time_utc
        and payload.get("archive_snapshot_id") == record.archive_snapshot_id
        and payload.get("sha256") == record.sha256
        and bool(payload.get("source_incomplete")) == bool(record.source_incomplete)
        and int(payload.get("nbytes", -1)) == int(record.nbytes)
    )
