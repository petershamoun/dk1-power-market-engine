"""Parse Energinet price records without filling gaps."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from dk1_power.data.errors import SchemaError
from dk1_power.data.schemas import DAY_AHEAD, ELSPOT
from dk1_power.data.timestamps import parse_naive_local, parse_source_utc, timestamps_consistent
from market_data.plan import NEIGHBOUR_ZONES, PriceBatch


@dataclass(frozen=True)
class NativePrice:
    delivery_time_utc: datetime
    local_wall: str
    price_area: str
    price_eur: float | None
    price_dkk: float | None
    source_dataset: str
    resolution: str

    @property
    def identity(self) -> tuple[datetime, str, str]:
        return (self.delivery_time_utc, self.price_area, self.source_dataset)


def parse_records(batch: PriceBatch, records: list[dict[str, object]]) -> list[NativePrice]:
    """Validate a page set and return native rows.

    Null prices stay null. Negative prices stay negative. DK1 and NL are
    rejected so this store cannot absorb the existing DK1 series or the
    empty NL filter.
    """

    parsed: list[NativePrice] = []
    seen: dict[tuple[datetime, str], NativePrice] = {}
    for index, record in enumerate(records):
        row = _parse_one(batch, record, index)
        previous = seen.get((row.delivery_time_utc, row.price_area))
        if previous is not None:
            raise SchemaError(
                f"{batch.dataset} record {index} repeats {row.price_area} at {row.delivery_time_utc.isoformat()}"
            )
        seen[(row.delivery_time_utc, row.price_area)] = row
        parsed.append(row)
    return parsed


def _parse_one(batch: PriceBatch, record: dict[str, object], index: int) -> NativePrice:
    if batch.dataset == ELSPOT.name:
        utc_name, local_name, eur_name, dkk_name = "HourUTC", "HourDK", "SpotPriceEUR", "SpotPriceDKK"
    elif batch.dataset == DAY_AHEAD.name:
        utc_name, local_name, eur_name, dkk_name = "TimeUTC", "TimeDK", "DayAheadPriceEUR", "DayAheadPriceDKK"
    else:
        raise SchemaError(f"unsupported dataset {batch.dataset}")
    missing = [name for name in (utc_name, local_name, "PriceArea", eur_name, dkk_name) if name not in record]
    if missing:
        raise SchemaError(f"{batch.dataset} record {index} is missing {missing}")
    area = record["PriceArea"]
    if not isinstance(area, str) or area not in batch.zones:
        raise SchemaError(f"{batch.dataset} record {index} has price area {area!r}, outside {batch.zones}")
    utc_raw = record[utc_name]
    local_raw = record[local_name]
    if not isinstance(utc_raw, str) or not isinstance(local_raw, str):
        raise SchemaError(f"{batch.dataset} record {index} has a non-text timestamp")
    if not timestamps_consistent(utc_raw, local_raw):
        raise SchemaError(f"{batch.dataset} record {index} local timestamp does not match UTC")
    instant = parse_source_utc(utc_raw)
    local_wall = parse_naive_local(local_raw).strftime("%Y-%m-%dT%H:%M:%S")
    if area not in NEIGHBOUR_ZONES:
        raise SchemaError(f"{batch.dataset} record {index} price area {area} is not a neighbour zone")
    return NativePrice(
        delivery_time_utc=instant,
        local_wall=local_wall,
        price_area=area,
        price_eur=_optional_price(record[eur_name], f"{batch.dataset} record {index} {eur_name}"),
        price_dkk=_optional_price(record[dkk_name], f"{batch.dataset} record {index} {dkk_name}"),
        source_dataset=batch.dataset,
        resolution=batch.resolution,
    )


def _optional_price(value: object, label: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SchemaError(f"{label} is not a number or null")
    number = float(value)
    if math.isnan(number) or math.isinf(number):
        return None
    return number
