"""Machine-readable reasons for excluding a vintage or a feature."""

from __future__ import annotations

from enum import StrEnum


class ReasonCode(StrEnum):
    """Why a vintage was selected or left out of an information set."""

    SELECTED = "selected"
    FUTURE_VINTAGE = "future_vintage"
    CONFLICTING_DUPLICATE = "conflicting_duplicate"
    UNKNOWN_AVAILABILITY = "unknown_availability"
    INCOMPATIBLE_UNIT = "incompatible_unit"
    INCOMPATIBLE_DEFINITION = "incompatible_definition"
    TRACK_NOT_ALLOWED = "track_not_allowed"
    MISSING_VALUE = "missing_value"
    NON_FINITE_VALUE = "non_finite_value"
    MISSING_INPUT = "missing_input"
    NO_ELIGIBLE_VINTAGE = "no_eligible_vintage"
    TARGET_DAY_LAG = "target_day_lag"
    LAG_NOT_OBSERVED = "lag_not_observed"
    INCOMPLETE_PRICE = "incomplete_price"
    INSUFFICIENT_HISTORY = "insufficient_history"
    INSUFFICIENT_TRAINING_LABELS = "insufficient_training_labels"
