"""Gross-consumption diagnostic. Rows are synthetic."""

from __future__ import annotations

import math
from datetime import UTC, datetime

from dk1_power.data.accounting import diagnose_gross_consumption
from dk1_power.data.schemas import SETTLEMENT
from tests.fixtures.synthetic import GROSS_CONSUMPTION_ADDENDS, settlement_record

INSTANT = datetime(2024, 6, 15, 10, tzinfo=UTC)


def analytical(record: dict[str, object]) -> dict[str, object]:
    row: dict[str, object] = {}
    for field in SETTLEMENT.fields:
        value = record.get(field.source)
        row[field.analytical] = value
    return row


def test_published_sum_omits_power_to_heat_and_losses() -> None:
    overrides = {name: 0.0 for name in GROSS_CONSUMPTION_ADDENDS}
    overrides["CentralPowerMWh"] = 100.0
    overrides["ExchangeGE_MWh"] = -30.0
    record = settlement_record(INSTANT, overrides=overrides)
    record["PowerToHeatMWh"] = 50.0
    record["GridLossTransmissionMWh"] = 80.0
    diagnostic = diagnose_gross_consumption(analytical(record), tolerance_mwh=0.001)
    assert diagnostic.status == "closed"
    assert diagnostic.reconstructed_mwh == 70.0
    assert diagnostic.discrepancy_mwh == 0.0
    assert diagnostic.missing_count == 0


def test_null_addend_is_not_described_as_zero() -> None:
    overrides = {name: 1.0 for name in GROSS_CONSUMPTION_ADDENDS}
    overrides["ExchangeGB_MWh"] = None
    record = settlement_record(INSTANT, overrides=overrides)
    diagnostic = diagnose_gross_consumption(analytical(record), tolerance_mwh=0.001)
    assert diagnostic.status == "closed_with_omissions"
    assert diagnostic.missing_components == ("ExchangeGB_MWh",)
    assert "not evidence" in diagnostic.message
    assert "zero" in diagnostic.message
    assert diagnostic.discrepancy_mwh == 0.0


def test_tolerance_keeps_the_discrepancy() -> None:
    record = settlement_record(INSTANT, addend=1.0)
    record["GrossConsumptionMWh"] = float(record["GrossConsumptionMWh"]) + 0.000229
    within = diagnose_gross_consumption(analytical(record), tolerance_mwh=0.001)
    outside = diagnose_gross_consumption(analytical(record), tolerance_mwh=1e-6)
    assert within.status == "closed"
    assert math.isclose(within.discrepancy_mwh, 0.000229, abs_tol=1e-9)
    assert outside.status == "discrepancy"
    assert math.isclose(outside.discrepancy_mwh, 0.000229, abs_tol=1e-9)
    assert outside.discrepancy_mwh != 0.0


def test_exchange_sign_import_and_export() -> None:
    base = {name: 0.0 for name in GROSS_CONSUMPTION_ADDENDS}
    base["CentralPowerMWh"] = 10.0
    imported = dict(base)
    imported["ExchangeNO_MWh"] = 4.0
    exported = dict(base)
    exported["ExchangeNO_MWh"] = -4.0
    import_row = diagnose_gross_consumption(
        analytical(settlement_record(INSTANT, overrides=imported)),
        tolerance_mwh=0.001,
    )
    export_row = diagnose_gross_consumption(
        analytical(settlement_record(INSTANT, overrides=exported)),
        tolerance_mwh=0.001,
    )
    assert import_row.reconstructed_mwh == 14.0
    assert export_row.reconstructed_mwh == 6.0
