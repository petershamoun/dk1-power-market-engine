"""Price transformations that stay defined for negative prices.

The identity leaves EUR/MWh unchanged. The inverse hyperbolic sine is the
variance-stabilising transform used by Uniejewski, Weron and Ziel (2018,
IEEE Transactions on Power Systems). It is an odd function, so a negative
price stays on the negative side of zero. A logarithm is not used.

Location and scale are the median and the median absolute deviation of the
training prices only. They are not estimated from the target day or from a
later evaluation year.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

# Below this MAD the training prices are effectively constant and asinh is not identified.
_MAD_FLOOR = 1e-8


@dataclass(frozen=True)
class PriceTransform:
    """Parameters of one training-sample price transform."""

    name: str
    location: float
    scale: float

    def apply(self, values: np.ndarray) -> np.ndarray:
        """Map EUR/MWh into the estimation space. Missing values stay missing."""

        array = np.asarray(values, dtype=float)
        if self.name == "identity":
            return array.copy()
        if self.name != "asinh":
            raise ValueError(f"unknown price transform {self.name!r}")
        return np.arcsinh((array - self.location) / self.scale)

    def invert(self, values: np.ndarray) -> np.ndarray:
        """Map an estimation-space forecast back to EUR/MWh."""

        array = np.asarray(values, dtype=float)
        if self.name == "identity":
            return array.copy()
        return self.location + self.scale * np.sinh(array)


IDENTITY = PriceTransform(name="identity", location=0.0, scale=1.0)


def fit_asinh(prices: np.ndarray) -> PriceTransform:
    """Median and MAD of the finite training prices.

    A training sample with no spread returns the identity. That sample cannot
    identify a scale, and the prices are not replaced with zero.
    """

    finite = np.asarray(prices, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return IDENTITY
    location = float(np.median(finite))
    mad = float(np.median(np.abs(finite - location)))
    if not math.isfinite(mad) or mad < _MAD_FLOOR:
        return IDENTITY
    return PriceTransform(name="asinh", location=location, scale=mad)


def fit_transform(name: str, prices: np.ndarray) -> PriceTransform:
    """Fit ``identity`` or ``asinh`` on ``prices`` alone."""

    if name == "identity":
        return IDENTITY
    if name == "asinh":
        return fit_asinh(prices)
    raise ValueError("price transform must be identity or asinh")
