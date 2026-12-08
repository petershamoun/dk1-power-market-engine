"""Ex-post empirical definitions for the DK1 research milestone.

No forecasting model is fit here. Settlement volumes are realised accounting
quantities. Prices stay out of every physical sum.
"""

from dk1_power.research.definitions import (
    BIN_WIDTH_MWH,
    HIGH_PRICE_EUR,
    MIN_BIN_COUNT,
    price_distribution_permitted,
    sample_role,
)

__all__ = [
    "BIN_WIDTH_MWH",
    "HIGH_PRICE_EUR",
    "MIN_BIN_COUNT",
    "price_distribution_permitted",
    "sample_role",
]
