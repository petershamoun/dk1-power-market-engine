"""Published gross-consumption diagnostic.

The diagnostic follows the Energinet definition checked on the Phase 1A
windows: production, including self-consumption, plus signed exchange.
Negative exchange is export. Power-to-heat and the three loss columns are
not addends. A null addend is omitted. Omission is not evidence that the
physical flow was zero.

The discrepancy is stored as calculated. It is not forced to zero. The
default tolerance is an accounting tolerance for published MWh values. It
is not the 1e-6 forecast-reconciliation tolerance.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from dk1_power.data.schemas import GROSS_CONSUMPTION_ADDENDS, SETTLEMENT

_NOT_ZERO = (
    "Null addends were omitted under the published gross-consumption convention. "
    "Omission is not evidence that the missing physical quantity was zero."
)


@dataclass(frozen=True)
class AccountingDiagnostic:
    reconstructed_mwh: float | None
    discrepancy_mwh: float | None
    missing_count: int
    missing_components: tuple[str, ...]
    status: str
    message: str

    def as_columns(self) -> dict[str, Any]:
        return {
            "derived_accounting_sum_mwh": self.reconstructed_mwh,
            "derived_accounting_discrepancy_mwh": self.discrepancy_mwh,
            "derived_missing_component_count": self.missing_count,
            "derived_missing_components": ",".join(self.missing_components),
            "derived_accounting_status": self.status,
        }


def diagnose_gross_consumption(
    row: dict[str, Any],
    *,
    tolerance_mwh: float,
) -> AccountingDiagnostic:
    """Compare published ``GrossConsumptionMWh`` with the omitted-null sum.

    ``row`` uses analytical column names. Missing components are reported
    with their source field names.
    """

    if tolerance_mwh < 0:
        raise ValueError("tolerance_mwh must be non-negative")
    present: list[float] = []
    missing: list[str] = []
    for source_name in GROSS_CONSUMPTION_ADDENDS:
        analytical = SETTLEMENT.analytical_name(source_name)
        value = row.get(analytical)
        if value is None or _is_nan(value):
            missing.append(source_name)
        else:
            present.append(float(value))
    reconstructed = float(np.sum(np.array(present, dtype=np.float64), dtype=np.float64)) if present else None
    published = row.get("gross_consumption_mwh")
    published_missing = published is None or _is_nan(published)
    if published_missing:
        return AccountingDiagnostic(
            reconstructed_mwh=reconstructed,
            discrepancy_mwh=None,
            missing_count=len(missing),
            missing_components=tuple(missing),
            status="missing_published_gross",
            message="Published GrossConsumptionMWh is null. No discrepancy was invented.",
        )
    if reconstructed is None:
        return AccountingDiagnostic(
            reconstructed_mwh=None,
            discrepancy_mwh=None,
            missing_count=len(missing),
            missing_components=tuple(missing),
            status="no_observed_addends",
            message=_NOT_ZERO,
        )
    discrepancy = float(published) - reconstructed
    within = abs(discrepancy) <= tolerance_mwh
    if within and not missing:
        status = "closed"
        message = f"Published gross consumption matches the sum of the observed addends within {tolerance_mwh} MWh."
    elif within:
        status = "closed_with_omissions"
        message = (
            "Published gross consumption matches the sum of the non-null addends "
            f"within {tolerance_mwh} MWh. {_NOT_ZERO}"
        )
    else:
        status = "discrepancy"
        message = (
            f"Accounting discrepancy is {discrepancy} MWh, outside the source-accounting "
            f"tolerance of {tolerance_mwh} MWh. The discrepancy was not forced to zero. "
            + (_NOT_ZERO if missing else "")
        ).strip()
    return AccountingDiagnostic(
        reconstructed_mwh=reconstructed,
        discrepancy_mwh=discrepancy,
        missing_count=len(missing),
        missing_components=tuple(missing),
        status=status,
        message=message,
    )


def _is_nan(value: object) -> bool:
    return isinstance(value, float) and np.isnan(value)
