"""Dataset contracts and the source-to-analytical field mapping.

Column names and types are the ones verified in the Phase 1A dictionary and
re-read from ``GET /meta/dataset/{name}`` on 7 December 2026. Extra metadata
columns are preserved in the raw snapshot and reported. Missing required
columns or changed types are incompatible schema changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

FieldKind = Literal["utc", "local_timestamp", "issue_timestamp", "string", "number"]


@dataclass(frozen=True)
class FieldMap:
    source: str
    analytical: str
    kind: FieldKind


@dataclass(frozen=True)
class DatasetSpec:
    name: str
    resolution: str
    step_minutes: int
    utc_field: str
    local_field: str
    key_fields: tuple[str, ...]
    analytical_keys: tuple[str, ...]
    fields: tuple[FieldMap, ...]
    sort: str
    discontinued: bool = False
    gross_addends: tuple[str, ...] = ()

    @property
    def required_columns(self) -> tuple[str, ...]:
        return tuple(field.source for field in self.fields)

    @property
    def column_kinds(self) -> dict[str, FieldKind]:
        return {field.source: field.kind for field in self.fields}

    @property
    def analytical_by_source(self) -> dict[str, str]:
        return {field.source: field.analytical for field in self.fields}

    @property
    def source_by_analytical(self) -> dict[str, str]:
        return {field.analytical: field.source for field in self.fields}

    def analytical_name(self, source: str) -> str:
        return self.analytical_by_source[source]


def _number(source: str, analytical: str) -> FieldMap:
    return FieldMap(source, analytical, "number")


_SETTLEMENT_FIELDS: tuple[FieldMap, ...] = (
    FieldMap("HourUTC", "hour_utc", "utc"),
    FieldMap("HourDK", "hour_dk", "local_timestamp"),
    FieldMap("PriceArea", "price_area", "string"),
    _number("CentralPowerMWh", "central_power_mwh"),
    _number("LocalPowerMWh", "local_power_mwh"),
    _number("CommercialPowerMWh", "commercial_power_mwh"),
    _number("LocalPowerSelfConMWh", "local_power_self_con_mwh"),
    _number("OffshoreWindLt100MW_MWh", "offshore_wind_lt_100mw_mwh"),
    _number("OffshoreWindGe100MW_MWh", "offshore_wind_ge_100mw_mwh"),
    _number("OnshoreWindLt50kW_MWh", "onshore_wind_lt_50kw_mwh"),
    _number("OnshoreWindGe50kW_MWh", "onshore_wind_ge_50kw_mwh"),
    _number("HydroPowerMWh", "hydro_power_mwh"),
    _number("SolarPowerLt10kW_MWh", "solar_power_lt_10kw_mwh"),
    _number("SolarPowerGe10Lt40kW_MWh", "solar_power_ge_10_lt_40kw_mwh"),
    _number("SolarPowerGe40kW_MWh", "solar_power_ge_40kw_mwh"),
    _number("SolarPowerSelfConMWh", "solar_power_self_con_mwh"),
    _number("UnknownProdMWh", "unknown_prod_mwh"),
    _number("ExchangeNO_MWh", "exchange_no_mwh"),
    _number("ExchangeSE_MWh", "exchange_se_mwh"),
    _number("ExchangeGE_MWh", "exchange_ge_mwh"),
    _number("ExchangeNL_MWh", "exchange_nl_mwh"),
    _number("ExchangeGB_MWh", "exchange_gb_mwh"),
    _number("ExchangeGreatBelt_MWh", "exchange_great_belt_mwh"),
    _number("GrossConsumptionMWh", "gross_consumption_mwh"),
    _number("GridLossTransmissionMWh", "grid_loss_transmission_mwh"),
    _number("GridLossInterconnectorsMWh", "grid_loss_interconnectors_mwh"),
    _number("GridLossDistributionMWh", "grid_loss_distribution_mwh"),
    _number("PowerToHeatMWh", "power_to_heat_mwh"),
)

# Published gross-consumption addends. Losses and power-to-heat are inside
# the balance already and are not added again. Null addends are omitted.
GROSS_CONSUMPTION_ADDENDS: tuple[str, ...] = (
    "CentralPowerMWh",
    "LocalPowerMWh",
    "CommercialPowerMWh",
    "LocalPowerSelfConMWh",
    "OffshoreWindLt100MW_MWh",
    "OffshoreWindGe100MW_MWh",
    "OnshoreWindLt50kW_MWh",
    "OnshoreWindGe50kW_MWh",
    "HydroPowerMWh",
    "SolarPowerLt10kW_MWh",
    "SolarPowerGe10Lt40kW_MWh",
    "SolarPowerGe40kW_MWh",
    "SolarPowerSelfConMWh",
    "UnknownProdMWh",
    "ExchangeNO_MWh",
    "ExchangeSE_MWh",
    "ExchangeGE_MWh",
    "ExchangeNL_MWh",
    "ExchangeGB_MWh",
    "ExchangeGreatBelt_MWh",
)

SETTLEMENT = DatasetSpec(
    name="ProductionConsumptionSettlement",
    resolution="PT1H",
    step_minutes=60,
    utc_field="HourUTC",
    local_field="HourDK",
    key_fields=("HourUTC", "PriceArea"),
    analytical_keys=("hour_utc", "price_area"),
    fields=_SETTLEMENT_FIELDS,
    sort="HourUTC",
    gross_addends=GROSS_CONSUMPTION_ADDENDS,
)

ELSPOT = DatasetSpec(
    name="Elspotprices",
    resolution="PT1H",
    step_minutes=60,
    utc_field="HourUTC",
    local_field="HourDK",
    key_fields=("HourUTC", "PriceArea"),
    analytical_keys=("hour_utc", "price_area"),
    fields=(
        FieldMap("HourUTC", "hour_utc", "utc"),
        FieldMap("HourDK", "hour_dk", "local_timestamp"),
        FieldMap("PriceArea", "price_area", "string"),
        _number("SpotPriceDKK", "spot_price_dkk"),
        _number("SpotPriceEUR", "spot_price_eur"),
    ),
    sort="HourUTC",
    discontinued=True,
)

DAY_AHEAD = DatasetSpec(
    name="DayAheadPrices",
    resolution="PT15M",
    step_minutes=15,
    utc_field="TimeUTC",
    local_field="TimeDK",
    key_fields=("TimeUTC", "TimeDK", "PriceArea"),
    analytical_keys=("time_utc", "time_dk", "price_area"),
    fields=(
        FieldMap("TimeUTC", "time_utc", "utc"),
        FieldMap("TimeDK", "time_dk", "local_timestamp"),
        FieldMap("PriceArea", "price_area", "string"),
        _number("DayAheadPriceEUR", "day_ahead_price_eur"),
        _number("DayAheadPriceDKK", "day_ahead_price_dkk"),
    ),
    sort="TimeUTC",
)

FORECAST = DatasetSpec(
    name="Forecasts_Hour",
    resolution="PT1H",
    step_minutes=60,
    utc_field="HourUTC",
    local_field="HourDK",
    key_fields=("HourUTC", "PriceArea", "ForecastType"),
    analytical_keys=("hour_utc", "price_area", "forecast_type"),
    fields=(
        FieldMap("HourUTC", "hour_utc", "utc"),
        FieldMap("HourDK", "hour_dk", "local_timestamp"),
        FieldMap("PriceArea", "price_area", "string"),
        FieldMap("ForecastType", "forecast_type", "string"),
        _number("ForecastDayAhead", "forecast_day_ahead"),
        _number("ForecastIntraday", "forecast_intraday"),
        _number("Forecast5Hour", "forecast_5_hour"),
        _number("Forecast1Hour", "forecast_1_hour"),
        _number("ForecastCurrent", "forecast_current"),
        FieldMap("TimestampUTC", "timestamp_utc", "issue_timestamp"),
        FieldMap("TimestampDK", "timestamp_dk", "local_timestamp"),
    ),
    sort="HourUTC",
)

DATASETS: dict[str, DatasetSpec] = {spec.name: spec for spec in (SETTLEMENT, ELSPOT, DAY_AHEAD, FORECAST)}

ANALYTICAL_TABLES: dict[str, str] = {
    "ProductionConsumptionSettlement": "settlement_hour",
    "Elspotprices": "elspot_hour",
    "DayAheadPrices": "dayahead_quarter",
    "Forecasts_Hour": "forecast_hour",
}

# ForecastDayAhead is documented as published at 18:00 Europe/Copenhagen on
# D-1. That schedule is not a verified issue timestamp. The proposed
# operational origin is 11:00 Europe/Copenhagen on D-1.
FORECAST_DAY_AHEAD_SCHEDULE = "18:00 Europe/Copenhagen on D-1"
FORECAST_PRE_GATE_ORIGIN = "11:00 Europe/Copenhagen on D-1"
FORECAST_CURRENT_ISSUE_FIELDS = ("TimestampUTC", "TimestampDK")


class ColumnMeta(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    db_column: str = Field(alias="dbColumn")
    data_type: str = Field(alias="dataType")
    primary_key_index: int | None = Field(default=None, alias="primaryKeyIndex")
    unit: str | None = None


class DatasetMetadata(BaseModel):
    """Subset of ``GET /meta/dataset/{name}`` used for schema checks."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    dataset_name: str = Field(alias="datasetName")
    resolution: str | None = None
    filter_column: str | None = Field(default=None, alias="filterColumn")
    data_from: str | None = Field(default=None, alias="dataFrom")
    data_to: str | None = Field(default=None, alias="dataTo")
    last_metadata_update: str | None = Field(default=None, alias="lastMetadataUpdate")
    columns: list[ColumnMeta]


def spec_for(dataset: str) -> DatasetSpec:
    try:
        return DATASETS[dataset]
    except KeyError as exc:
        known = ", ".join(DATASETS)
        raise KeyError(f"Unknown dataset {dataset!r}. Known datasets: {known}") from exc
