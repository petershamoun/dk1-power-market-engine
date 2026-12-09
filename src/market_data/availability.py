"""When a stored neighbour price may be used as a day-ahead feature.

The store keeps every published delivery interval. Eligibility is applied
when a lag is read, not by deleting rows.

The availability clock is the Phase 2B reconstructed auction rule,
``reconstructed_day_ahead_auction_18:00_europe_copenhagen_d_minus_1``.
A price for local delivery date D is treated as known at 18:00
Europe/Copenhagen on D−1. That instant is not a verified publication
timestamp. Energinet does not provide one, and the retrieval time is not
used in its place.

Two further rules both have to hold:

1. Same-delivery-day auction exclusion. DK1 and these neighbouring zones
   clear in the same SDAC auction. A neighbour price may enter the
   information set for target delivery date T only when its own Danish
   delivery date is strictly earlier than T. At the 11:00 Europe/Copenhagen
   origin on D−1, the 18:00 clock has not yet passed, so delivery day D is
   excluded.

2. Autumn DST lag protection. A fixed 24-hour UTC lag is the previous
   delivery day on a 23-hour or 24-hour Danish day. On a 25-hour day the
   last hour, and the last four quarter-hours, land on local midnight of
   the same delivery day. That midnight cleared in the same auction. The
   lag is dropped. The stored prices are kept.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

from dk1_power.data.timestamps import COPENHAGEN
from dk1_power.forecasting.prices import reconstructed_auction_available_at

ORIGIN_LOCAL = time(11, 0)
PUBLICATION_READY_LOCAL = time(18, 0)


def danish_delivery_date(instant: datetime) -> date:
    """Europe/Copenhagen calendar date of a UTC delivery instant."""

    if instant.tzinfo is None:
        raise ValueError("delivery instants must be timezone-aware UTC")
    return instant.astimezone(COPENHAGEN).date()


def latest_published_delivery_date(origin_day: date, origin_time: time) -> date:
    """Latest delivery date treated as known at this local clock.

    The threshold is the forecasting package's reconstructed 18:00 rule.
    Before 18:00 Europe/Copenhagen, delivery on the next local date is not
    yet treated as known. The original auction publication timestamp remains
    unknown.
    """

    origin = datetime.combine(origin_day, origin_time, tzinfo=COPENHAGEN).astimezone(UTC)
    candidate = origin_day + timedelta(days=1)
    probe = datetime.combine(candidate, time(12, 0), tzinfo=COPENHAGEN).astimezone(UTC)
    if reconstructed_auction_available_at(probe) <= origin:
        return candidate
    return origin_day


def price_is_from_earlier_auction(price_day: date, target_day: date) -> bool:
    """True when the price cleared in an auction before the target day."""

    return price_day < target_day


def usable_utc_lag(target: datetime, *, hours: int) -> datetime | None:
    """UTC instant ``hours`` earlier, or None when that lag is not yet published.

    None covers the autumn case, where the lagged instant still falls on the
    target's Danish delivery date. It also covers any other lag that does
    not move to a strictly earlier delivery date.
    """

    if hours <= 0:
        raise ValueError("lag hours must be positive")
    if target.tzinfo is None:
        raise ValueError("target instants must be timezone-aware UTC")
    lagged = target.astimezone(UTC) - timedelta(hours=hours)
    if not price_is_from_earlier_auction(danish_delivery_date(lagged), danish_delivery_date(target)):
        return None
    return lagged
