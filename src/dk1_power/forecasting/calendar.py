"""Calendar features known before any forecast origin.

Danish public holidays follow the civil calendar, including the abolition of
Great Prayer Day from 2024. Constitution Day is a separate indicator. None of
these clocks is estimated from prices.
"""

from __future__ import annotations

import math
from datetime import date, timedelta

from dk1_power.forecasting.origin import TimedDelivery


def easter_sunday(year: int) -> date:
    """Gregorian Easter Sunday, Anonymous algorithm."""

    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def danish_public_holidays(year: int) -> frozenset[date]:
    """Legal public holidays in Denmark for ``year``.

    Great Prayer Day is included through 2023 and omitted from 2024, when it
    was abolished. 5 June is not in this set.
    """

    easter = easter_sunday(year)
    holidays = {
        date(year, 1, 1),
        easter - timedelta(days=3),
        easter - timedelta(days=2),
        easter,
        easter + timedelta(days=1),
        easter + timedelta(days=39),
        easter + timedelta(days=49),
        easter + timedelta(days=50),
        date(year, 12, 25),
        date(year, 12, 26),
    }
    if year <= 2023:
        holidays.add(easter + timedelta(days=26))
    return frozenset(holidays)


def is_public_holiday(day: date) -> bool:
    return day in danish_public_holidays(day.year)


def is_constitution_day(day: date) -> bool:
    """5 June. A separate indicator from the legal public-holiday set."""

    return day.month == 6 and day.day == 5


def calendar_feature_values(delivery: TimedDelivery, *, hour_count: int, quarter_hour_regime: bool) -> dict[str, float]:
    """Deterministic functions of the delivery timestamp.

    ``hour_count`` is 23, 24 or 25. ``quarter_hour_regime`` is true when the
    hourly price is an arithmetic mean of quarter-hour auction prices.
    """

    day = delivery.local_date
    hour_angle = 2.0 * math.pi * delivery.local_hour / 24.0
    doy_angle = 2.0 * math.pi * day.timetuple().tm_yday / 366.0
    weekday_angle = 2.0 * math.pi * day.weekday() / 7.0
    return {
        "sin_local_hour": math.sin(hour_angle),
        "cos_local_hour": math.cos(hour_angle),
        "sin_local_hour_2": math.sin(2.0 * hour_angle),
        "cos_local_hour_2": math.cos(2.0 * hour_angle),
        "sin_day_of_year": math.sin(doy_angle),
        "cos_day_of_year": math.cos(doy_angle),
        "sin_weekday": math.sin(weekday_angle),
        "cos_weekday": math.cos(weekday_angle),
        "is_public_holiday": 1.0 if is_public_holiday(day) else 0.0,
        "is_constitution_day": 1.0 if is_constitution_day(day) else 0.0,
        "is_daylight_time": 1.0 if _is_daylight(delivery) else 0.0,
        "is_clock_change_day": 1.0 if hour_count != 24 else 0.0,
        "local_hour_occurrence": float(delivery.local_hour_occurrence),
        "is_quarter_hour_regime": 1.0 if quarter_hour_regime else 0.0,
    }


def _is_daylight(delivery: TimedDelivery) -> bool:
    """True when the delivery instant is on UTC+2 in Europe/Copenhagen."""

    from dk1_power.data.timestamps import COPENHAGEN

    local = delivery.delivery_time_utc.astimezone(COPENHAGEN)
    offset = local.utcoffset()
    if offset is None:
        raise ValueError("Copenhagen offset is missing")
    return offset.total_seconds() == 2 * 3600
