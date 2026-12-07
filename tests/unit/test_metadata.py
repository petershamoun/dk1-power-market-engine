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


def test_null_numeric_is_allowed() -> None:
    from datetime import UTC, datetime

    record = settlement_record(datetime(2024, 6, 15, 10, tzinfo=UTC), overrides={"ExchangeGB_MWh": None})
    check_records(SETTLEMENT, [record])
    assert record["ExchangeGB_MWh"] is None
