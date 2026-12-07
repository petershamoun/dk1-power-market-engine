"""Metadata parsing and schema compatibility."""

from __future__ import annotations

import pytest

from dk1_power.data.errors import SchemaError
from dk1_power.data.metadata import check_metadata, check_records, metadata_hash
from tests.fixtures.synthetic import metadata_payload, settlement_record, spec

SETTLEMENT = spec("ProductionConsumptionSettlement")


def test_metadata_accepts_verified_columns() -> None:
    payload = metadata_payload(SETTLEMENT)
    checked = check_metadata(SETTLEMENT, payload)
    assert checked.primary_key == ("HourUTC", "PriceArea")
    assert checked.extra_columns == ()
    assert checked.metadata_hash == metadata_hash(payload)


def test_missing_column_is_incompatible() -> None:
    payload = metadata_payload(SETTLEMENT, drop={"ExchangeGE_MWh"})
    with pytest.raises(SchemaError, match="ExchangeGE_MWh"):
        check_metadata(SETTLEMENT, payload)


def test_retyped_column_is_incompatible() -> None:
    payload = metadata_payload(SETTLEMENT, retype={"GrossConsumptionMWh": "string"})
    with pytest.raises(SchemaError, match="GrossConsumptionMWh"):
        check_metadata(SETTLEMENT, payload)


def test_extra_column_is_reported() -> None:
    payload = metadata_payload(SETTLEMENT, extra="UnexpectedColumn")
    checked = check_metadata(SETTLEMENT, payload)
    assert checked.extra_columns == ("UnexpectedColumn",)


def test_record_type_change_is_rejected() -> None:
    record = settlement_record(__import__("datetime").datetime(2024, 6, 15, 10, tzinfo=__import__("datetime").UTC))
    record["CentralPowerMWh"] = "not-a-number"
    with pytest.raises(SchemaError, match="CentralPowerMWh"):
        check_records(SETTLEMENT, [record])


def test_resolution_change_is_rejected() -> None:
    from dk1_power.data.schemas import spec_for

    elspot = spec_for("Elspotprices")
    for resolution in ("PT15M", "15 minutes (PT15M)"):
        payload = metadata_payload(elspot, resolution=resolution)
        with pytest.raises(SchemaError, match="resolution"):
            check_metadata(elspot, payload)


def test_documented_resolution_spellings_are_accepted() -> None:
    from dk1_power.data.schemas import spec_for

    elspot = spec_for("Elspotprices")
    for resolution in ("PT1H", "1 hour (PT1H)"):
        check_metadata(elspot, metadata_payload(elspot, resolution=resolution))


def test_incompatible_price_unit_is_rejected() -> None:
    from dk1_power.data.schemas import spec_for

    elspot = spec_for("Elspotprices")
    payload = metadata_payload(elspot, reunit={"SpotPriceEUR": "EUR/kWh"})
    with pytest.raises(SchemaError, match="SpotPriceEUR"):
        check_metadata(elspot, payload)


def test_equivalent_price_unit_spellings_are_accepted() -> None:
    from dk1_power.data.schemas import spec_for

    elspot = spec_for("Elspotprices")
    check_metadata(elspot, metadata_payload(elspot, reunit={"SpotPriceEUR": "EUR per MWh"}))
    check_metadata(elspot, metadata_payload(elspot, reunit={"SpotPriceEUR": "EUR/MWh"}))


def test_timestamp_description_must_match_the_verified_zone() -> None:
    from dk1_power.data.schemas import spec_for

    elspot = spec_for("Elspotprices")
    rejected = metadata_payload(elspot, descriptions={"HourUTC": "shown in _Danish time zone_"})
    with pytest.raises(SchemaError, match="HourUTC"):
        check_metadata(elspot, rejected)
    accepted = metadata_payload(
        elspot,
        descriptions={
            "HourUTC": "shown in _UTC time zone_",
            "HourDK": "shown in _Danish time zone_",
        },
    )
    check_metadata(elspot, accepted)


def test_null_numeric_is_allowed() -> None:
    from datetime import UTC, datetime

    record = settlement_record(datetime(2024, 6, 15, 10, tzinfo=UTC), overrides={"ExchangeGB_MWh": None})
    check_records(SETTLEMENT, [record])
    assert record["ExchangeGB_MWh"] is None


def test_wrong_price_area_non_finite_and_misalignment_are_structural() -> None:
    from datetime import UTC, datetime, timedelta

    from tests.fixtures.synthetic import elspot_record

    instant = datetime(2024, 6, 15, 10, tzinfo=UTC)
    elspot = __import__("dk1_power.data.schemas", fromlist=["spec_for"]).spec_for("Elspotprices")
    foreign = elspot_record(instant, 10.0)
    foreign["PriceArea"] = "DK2"
    with pytest.raises(SchemaError, match="DK2"):
        check_records(elspot, [foreign], price_area="DK1")
    for bad in (float("nan"), float("inf"), float("-inf")):
        broken = elspot_record(instant, 10.0)
        broken["SpotPriceEUR"] = bad
        with pytest.raises(SchemaError, match="finite"):
            check_records(elspot, [broken])
    shifted = elspot_record(instant + timedelta(minutes=30), 10.0)
    with pytest.raises(SchemaError, match="aligned"):
        check_records(elspot, [shifted])
    negative = elspot_record(instant, -440.1)
    check_records(elspot, [negative])
    huge = settlement_record(instant, overrides={"GridLossTransmissionMWh": 64000.0})
    check_records(SETTLEMENT, [huge])
    assert huge["GridLossTransmissionMWh"] == 64000.0


def test_contradictory_local_timestamp_is_one_analytical_identity() -> None:
    from datetime import UTC, datetime

    from dk1_power.data.schemas import spec_for
    from tests.fixtures.synthetic import quarter_record

    instant = datetime(2025, 10, 1, 0, tzinfo=UTC)
    first = quarter_record(instant, 10.0)
    second = quarter_record(instant, 12.0)
    second["TimeDK"] = "2025-10-01T05:00:00"
    with pytest.raises(SchemaError, match="analytical UTC key"):
        check_records(spec_for("DayAheadPrices"), [first, second])


def test_equivalent_utc_spellings_are_one_analytical_identity() -> None:
    from datetime import UTC, datetime

    from dk1_power.data.metadata import analytical_identity
    from dk1_power.data.schemas import spec_for
    from tests.fixtures.synthetic import elspot_record, forecast_record

    instant = datetime(2024, 6, 15, 0, tzinfo=UTC)
    elspot = spec_for("Elspotprices")
    plain = elspot_record(instant, 10.0)
    zulu = elspot_record(instant, 11.0)
    zulu["HourUTC"] = "2024-06-15T00:00:00Z"
    assert analytical_identity(elspot, plain) == analytical_identity(elspot, zulu)
    assert analytical_identity(elspot, plain)[1] == "DK1"
    with pytest.raises(SchemaError, match="analytical UTC key"):
        check_records(elspot, [plain, zulu])
    forecast = spec_for("Forecasts_Hour")
    offshore = forecast_record(instant, "Offshore Wind")
    offshore_z = forecast_record(instant, "Offshore Wind")
    offshore_z["HourUTC"] = "2024-06-15T00:00:00Z"
    solar = forecast_record(instant, "Solar")
    assert analytical_identity(forecast, offshore) == analytical_identity(forecast, offshore_z)
    assert analytical_identity(forecast, offshore) != analytical_identity(forecast, solar)
    check_records(forecast, [offshore, solar])
    with pytest.raises(SchemaError, match="analytical UTC key"):
        check_records(forecast, [offshore, offshore_z])


def test_forecast_type_is_required() -> None:
    from datetime import UTC, datetime

    from dk1_power.data.schemas import spec_for
    from tests.fixtures.synthetic import forecast_record

    record = forecast_record(datetime(2024, 6, 15, 10, tzinfo=UTC), "Consumption")
    with pytest.raises(SchemaError, match="ForecastType"):
        check_records(spec_for("Forecasts_Hour"), [record])
