"""Coverage of the planned delivery window against stored snapshots.

A checksummed file is a stored run. It is fully usable delivery-day coverage
only when the stored initialisation is the one the plan selected, the required
leads and variables are present, and the cycle is not a known incomplete
source run. Missing hours stay missing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from dk1_power.forecasting.origin import as_utc, delivery_horizon
from dk1_power.weather_data.errors import ChecksumError
from dk1_power.weather_data.plan import PlannedRun, plan_window
from dk1_power.weather_data.spec import KNOWN_INCOMPLETE_INITS_UTC, NATIVE_VARIABLES
from dk1_power.weather_data.store import StoredRun, WeatherLayout, read_index, verify_snapshot


@dataclass(frozen=True)
class CoverageReport:
    expected_days: int
    stored_days: int
    usable_days: int
    missing_days: tuple[str, ...]
    unusable_days: tuple[str, ...]
    no_eligible_days: tuple[str, ...]
    source_incomplete_days: tuple[str, ...]
    known_incomplete_inits: tuple[str, ...]
    dst_days: tuple[str, ...]


def coverage(layout: WeatherLayout, start: date, end: date) -> CoverageReport:
    planned = plan_window(start, end)
    missing = []
    unusable = []
    ineligible = []
    incomplete = []
    dst = []
    stored = 0
    usable = 0
    for item in planned:
        key = item.delivery_local_date.isoformat()
        if item.local_hour_count != 24:
            dst.append(f"{key}:{item.local_hour_count}")
        if item.source_incomplete:
            incomplete.append(key)
        if item.status != "planned":
            ineligible.append(key)
            continue
        status = assess_stored_run(layout, item)
        if status == "usable":
            stored += 1
            usable += 1
            continue
        if status == "not_stored":
            missing.append(key)
            continue
        if status != "checksum_failed":
            stored += 1
        unusable.append(f"{key}:{status}")
    return CoverageReport(
        expected_days=len(planned),
        stored_days=stored,
        usable_days=usable,
        missing_days=tuple(missing),
        unusable_days=tuple(unusable),
        no_eligible_days=tuple(ineligible),
        source_incomplete_days=tuple(incomplete),
        known_incomplete_inits=tuple(sorted(KNOWN_INCOMPLETE_INITS_UTC)),
        dst_days=tuple(dst),
    )


def assess_stored_run(layout: WeatherLayout, planned: PlannedRun) -> str:
    """Classify one planned day after reading the snapshot, not only the index."""

    if planned.status != "planned" or planned.init_time_utc is None:
        return "no_eligible_run"
    key = as_utc(planned.init_time_utc).isoformat()
    rows = [row for row in read_index(layout) if row.delivery_local_date == planned.delivery_local_date.isoformat()]
    rows = [row for row in rows if row.status == "complete"]
    if not rows:
        return "not_stored"
    if len(rows) != 1 or rows[0].init_time_utc != key or rows[0].role != planned.role:
        return "role_mismatch"
    record = rows[0]
    try:
        verify_snapshot(layout, record)
    except ChecksumError:
        return "checksum_failed"
    return _observation_status(record, planned)


def _observation_status(record: StoredRun, planned: PlannedRun) -> str:
    table = pq.read_table(record.path)
    names = set(table.column_names)
    required = set(NATIVE_VARIABLES) | {"lead_hours", "valid_time_utc", "temperature_2m"}
    if not required <= names:
        return "missing_variables"
    leads = {int(value) for value in table.column("lead_hours").to_pylist()}
    if any(lead not in leads for lead in planned.lead_hours):
        return "missing_leads"
    if 0 in planned.lead_hours and _lead0_shortwave_was_filled(table):
        return "lead0_shortwave_filled"
    missing_hours = _missing_delivery_hours(table, planned.delivery_local_date)
    if record.source_incomplete or planned.source_incomplete:
        return "source_incomplete"
    if missing_hours:
        return "missing_observations"
    return "usable"


def _lead0_shortwave_was_filled(table: pa.Table) -> bool:
    lead = np.asarray(table.column("lead_hours").to_numpy(zero_copy_only=False))
    values = np.asarray(
        table.column("downward_short_wave_radiation_flux_surface").to_numpy(zero_copy_only=False),
        dtype=np.float64,
    )
    lead0 = values[lead == 0]
    if lead0.size == 0:
        return False
    return bool(np.isfinite(lead0).any())


def _missing_delivery_hours(table: pa.Table, delivery_local_date: date) -> int:
    horizon = delivery_horizon(delivery_local_date)
    starts = {as_utc(row.delivery_time_utc) for row in horizon.hourly}
    valid = [_as_utc(value) for value in table.column("valid_time_utc").to_pylist()]
    temperature = np.asarray(table.column("temperature_2m").to_numpy(zero_copy_only=False), dtype=np.float64)
    missing = 0
    for start in starts:
        mask = [stamp == start for stamp in valid]
        if not any(mask):
            missing += 1
            continue
        if not np.isfinite(temperature[np.asarray(mask)]).any():
            missing += 1
    return missing


def _as_utc(value: object):
    if value is None:
        return None
    return as_utc(value)  # type: ignore[arg-type]


def planned_summary(runs: tuple[PlannedRun, ...]) -> dict[str, int]:
    return {
        "days": len(runs),
        "planned": sum(1 for item in runs if item.status == "planned"),
        "no_eligible_run": sum(1 for item in runs if item.status == "no_eligible_run"),
        "source_incomplete": sum(1 for item in runs if item.source_incomplete),
        "primary_runs": sum(1 for item in runs if item.role == "primary_00utc_d_minus_1"),
        "fallback_runs": sum(1 for item in runs if item.role == "fallback_12utc_d_minus_2"),
        "estimated_bytes": sum(item.estimated_bytes for item in runs),
    }
