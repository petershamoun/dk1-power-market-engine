"""Shared fixtures. Ordinary tests do not open a socket."""

from __future__ import annotations

from pathlib import Path

import pytest

from dk1_power.config import Settings


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    path = tmp_path / "data"
    path.mkdir()
    return path


@pytest.fixture
def settings(data_dir: Path) -> Settings:
    return Settings(
        data_dir=data_dir,
        min_interval_seconds=0,
        backoff_jitter_ratio=0,
        backoff_base_seconds=0.5,
        max_retry_seconds=30,
        max_attempts=4,
        page_limit=10,
        max_pages=20,
        chunk_days=31,
        accounting_tolerance_mwh=0.001,
    )
