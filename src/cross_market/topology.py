"""How the stored bidding zones relate to the DK1 settlement identity.

Price zones are auction areas. A settlement exchange column is a measured
flow only at the geography that column names. Price convergence is not a
measurement of spare interconnector capacity.
"""

from __future__ import annotations

from dataclasses import dataclass

from market_data.plan import NEIGHBOUR_ZONES

DK1_ZONE = "DK1"
PRICE_UNIT = "EUR/MWh"
ZONES: tuple[str, ...] = (DK1_ZONE, *NEIGHBOUR_ZONES)


@dataclass(frozen=True)
class ZoneLink:
    """One stored price zone and what this warehouse can say about its link to DK1."""

    zone: str
    status: str
    evidence: str


# Status values are warehouse statements, not a cable map.
DOCUMENTED_DK1_LINK = "documented_dk1_link"
COUNTRY_EXCHANGE_NOT_ZONE_RESOLVED = "country_exchange_not_zone_resolved"
SWEDEN_EXCHANGE_NOT_ZONE_RESOLVED = "sweden_exchange_not_zone_resolved"

ZONE_LINKS: dict[str, ZoneLink] = {
    "DK2": ZoneLink(
        zone="DK2",
        status=DOCUMENTED_DK1_LINK,
        evidence=(
            "The data dictionary names ExchangeGreatBelt_MWh as the DK1–DK2 link. "
            "It is an internal Danish connection, not a foreign border."
        ),
    ),
    "DE": ZoneLink(
        zone="DE",
        status=COUNTRY_EXCHANGE_NOT_ZONE_RESOLVED,
        evidence=(
            "ExchangeGE_MWh is exchange with Germany. The price area in the neighbour store is DE. "
            "The exchange column is not a verified meter for that bidding zone alone."
        ),
    ),
    "NO2": ZoneLink(
        zone="NO2",
        status=COUNTRY_EXCHANGE_NOT_ZONE_RESOLVED,
        evidence=(
            "ExchangeNO_MWh is exchange with Norway. The stored Norwegian price area is NO2. "
            "The exchange column is not labelled NO2."
        ),
    ),
    "SE3": ZoneLink(
        zone="SE3",
        status=SWEDEN_EXCHANGE_NOT_ZONE_RESOLVED,
        evidence=(
            "ExchangeSE_MWh is exchange with Sweden and is not split by bidding zone. "
            "A SE3 price is not, by itself, evidence of a direct DK1–SE3 cable."
        ),
    ),
    "SE4": ZoneLink(
        zone="SE4",
        status=SWEDEN_EXCHANGE_NOT_ZONE_RESOLVED,
        evidence=(
            "ExchangeSE_MWh is exchange with Sweden and is not split by bidding zone. "
            "A SE4 price is not, by itself, evidence of a direct DK1–SE4 cable."
        ),
    ),
}


def link_for(zone: str) -> ZoneLink:
    try:
        return ZONE_LINKS[zone]
    except KeyError as exc:
        raise ValueError(f"{zone} is not a stored neighbour zone") from exc
