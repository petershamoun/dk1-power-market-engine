"""Duration-weighted radiation windows.

GFS downward shortwave at lead ``h`` is the mean from the previous 6-hour
reset through valid time ``h``. Lead 0 has no window. The hourly mean is the
difference of those duration-weighted totals. Its interval is the hour that
ends at the valid time, so the settlement hour that starts at ``T`` uses the
hourly mean whose interval starts at ``T``.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np

from dk1_power.forecasting.origin import as_utc


def window_duration_hours(lead_hours: int) -> int | None:
    """Hours covered by the native running mean at ``lead_hours``.

    Lead 0 has no average. Otherwise the window restarts at 0, 6, 12, 18, ...
    """

    if lead_hours < 0:
        raise ValueError("lead must be non-negative")
    if lead_hours == 0:
        return None
    start = ((lead_hours - 1) // 6) * 6
    return lead_hours - start


def native_window(init_time_utc: datetime, lead_hours: int) -> tuple[datetime, datetime] | None:
    """Start and end of the native running average. End is the valid time."""

    duration = window_duration_hours(lead_hours)
    if duration is None:
        return None
    end = as_utc(init_time_utc) + timedelta(hours=lead_hours)
    return end - timedelta(hours=duration), end


def hourly_window(init_time_utc: datetime, lead_hours: int) -> tuple[datetime, datetime] | None:
    """The one-hour interval ending at the valid time of ``lead_hours``."""

    if lead_hours <= 0:
        return None
    end = as_utc(init_time_utc) + timedelta(hours=lead_hours)
    return end - timedelta(hours=1), end


def hourly_means(native_average: np.ndarray) -> np.ndarray:
    """Invert running means along axis 0.

    ``native_average[h]`` is the GFS mean ending at lead ``h``. Negative
    rounding residue is preserved. Lead 0 stays missing.
    """

    if native_average.ndim < 1:
        raise ValueError("native average needs a lead axis")
    source = np.asarray(native_average, dtype=np.float64)
    hourly = np.full(source.shape, np.nan, dtype=np.float64)
    for lead in range(1, source.shape[0]):
        duration = window_duration_hours(lead)
        if duration is None:
            continue
        if duration == 1:
            hourly[lead] = source[lead]
        else:
            hourly[lead] = source[lead] * duration - source[lead - 1] * (duration - 1)
    return hourly


def window_closure_error(native_average: np.ndarray, hourly: np.ndarray) -> np.ndarray:
    """Stored running mean minus the mean of the recovered hours in that window.

    A zero error is the linear identity. It is not an independent observation.
    """

    source = np.asarray(native_average, dtype=np.float64)
    recovered = np.asarray(hourly, dtype=np.float64)
    error = np.full(source.shape[0], np.nan, dtype=np.float64)
    for lead in range(1, source.shape[0]):
        duration = window_duration_hours(lead)
        if duration is None:
            continue
        piece = recovered[lead - duration + 1 : lead + 1]
        if piece.shape[0] != duration:
            continue
        if np.isfinite(piece).all() and np.isfinite(source[lead]).all():
            error[lead] = float(np.max(np.abs(np.mean(piece, axis=0) - source[lead])))
    return error
