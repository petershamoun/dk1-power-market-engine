"""Chronological research periods.

2025 and 2026 have already been described. They are retrospective evaluation
windows, not untouched outcomes. The prospective log starts empty.
"""

from __future__ import annotations

from datetime import date

SPECIFICATION_START = date(2020, 1, 1)
SELECTION_START = date(2024, 1, 1)
PSEUDO_OOS_START = date(2025, 1, 1)
STRESS_START = date(2026, 1, 1)
PROSPECTIVE_START = date(2027, 1, 1)

PERIOD_ROLE: dict[str, str] = {
    "specification": (
        "Initial specification and estimation for 2020-2023. "
        "Scores in this window are not the model-selection criterion."
    ),
    "hyperparameter_selection": (
        "Hyperparameter selection for 2024. The chosen penalty is frozen before 2025 is scored."
    ),
    "pseudo_out_of_sample": (
        "Retrospective pseudo-out-of-sample evaluation for 2025. "
        "These delivery days were already described and are not untouched outcomes."
    ),
    "stress": (
        "Retrospective stress evaluation for 2026. "
        "These delivery days were already described and are not untouched outcomes."
    ),
    "prospective": "Prospective forecast log. No origins are issued by this baseline engine.",
    "before_sample": "Delivery dates before the 2020 specification window.",
}


def period_name(local_day: date) -> str:
    """Name the research role of a Danish delivery date."""

    if local_day < SPECIFICATION_START:
        return "before_sample"
    if local_day < SELECTION_START:
        return "specification"
    if local_day < PSEUDO_OOS_START:
        return "hyperparameter_selection"
    if local_day < STRESS_START:
        return "pseudo_out_of_sample"
    if local_day < PROSPECTIVE_START:
        return "stress"
    return "prospective"


def describes_outcomes_as_untouched(name: str) -> bool:
    """The baseline engine has no untouched 2025 or 2026 window."""

    if name in {"pseudo_out_of_sample", "stress", "hyperparameter_selection", "specification"}:
        return False
    return False
