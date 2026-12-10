"""LASSO and elastic-net fits with the penalty chosen inside the training sample.

Columns are standardised on the rows passed to ``fit_penalised``. The
intercept is not penalised. A candidate that uses as many coefficients as observations is discarded.
A sparse fit with a numerically zero residual is kept.

LASSO (``l1_ratio`` of 1) is scikit-learn's ``LassoLarsIC`` with the AIC
criterion. That is the estimator used by the epftoolbox LEAR reference.
When the training sample is no larger than the design, the OLS noise
variance is not identified, so the variance of the training target is
supplied instead. That rule is fixed; it is not chosen on a later year.

Elastic net is scikit-learn's coordinate-descent ``ElasticNet``. The alpha
grid is an argument. Among grid points, and the intercept-only model, the
Gaussian AIC chooses the penalty. The grid is not a search over 2025 or 2026.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

import numpy as np
from sklearn.linear_model import ElasticNet, LassoLarsIC

_COEF_TOLERANCE = 1e-8
_RSS_FLOOR = 1e-12


@dataclass(frozen=True)
class PenalisedFit:
    """Coefficients in the original column units, plus the training moments."""

    coef: np.ndarray
    intercept: float
    alpha: float | None
    df: int
    aic: float
    column_center: np.ndarray
    column_scale: np.ndarray
    rows: int


class FitCache:
    """Reuse a penalised fit when the training sample and penalty are identical.

    The cache stores coefficients, not the design matrix. A different training
    row, target, or penalty is a miss. Callers must not mutate the returned arrays.
    """

    def __init__(self) -> None:
        self.hits = 0
        self.misses = 0
        self._store: dict[bytes, PenalisedFit] = {}

    def get(self, key: bytes) -> PenalisedFit | None:
        found = self._store.get(key)
        if found is None:
            self.misses += 1
            return None
        self.hits += 1
        return found

    def put(self, key: bytes, value: PenalisedFit) -> None:
        self._store[key] = value


def fit_penalised(
    features: np.ndarray,
    target: np.ndarray,
    *,
    alphas: tuple[float, ...],
    l1_ratio: float,
    cache: FitCache | None = None,
) -> PenalisedFit:
    """Choose a penalised linear fit by AIC on this sample only."""

    if l1_ratio <= 0.0 or l1_ratio > 1.0:
        raise ValueError("l1_ratio must be in (0, 1]")
    if any(alpha <= 0.0 for alpha in alphas):
        raise ValueError("penalties must be positive")
    design = np.asarray(features, dtype=float)
    response = np.asarray(target, dtype=float)
    if design.ndim != 2 or response.shape != (design.shape[0],):
        raise ValueError("features and target must have matching rows")
    key = _cache_key(design, response, alphas, l1_ratio) if cache is not None else None
    if cache is not None and key is not None:
        cached = cache.get(key)
        if cached is not None:
            return cached
    fitted = _fit_penalised(design, response, alphas=alphas, l1_ratio=l1_ratio)
    if cache is not None and key is not None:
        cache.put(key, fitted)
    return fitted


def _fit_penalised(
    design: np.ndarray,
    response: np.ndarray,
    *,
    alphas: tuple[float, ...],
    l1_ratio: float,
) -> PenalisedFit:
    rows, columns = design.shape
    center = design.mean(axis=0) if columns and rows else np.zeros(columns)
    scale = design.std(axis=0, ddof=0) if columns and rows else np.ones(columns)
    null = _null_fit(response, columns, center, scale)
    if rows < 2 or columns == 0 or float(np.var(response)) <= _RSS_FLOOR:
        return null
    keep = scale >= 1e-8
    if not np.any(keep):
        return null
    standardised = (design[:, keep] - center[keep]) / scale[keep]
    if l1_ratio == 1.0:
        return _fit_lars(design, response, keep, center, scale, null, standardised)
    candidates = [null]
    estimator = _elastic_net(l1_ratio)
    for alpha in sorted(alphas, reverse=True):
        estimator.set_params(alpha=float(alpha))
        estimator.fit(standardised, response)
        recorded = _record_fit(
            design,
            response,
            keep,
            center,
            scale,
            slope_on_standard=np.asarray(estimator.coef_, dtype=float),
            intercept_on_standard=float(estimator.intercept_),
            alpha=float(alpha),
            null=None,
        )
        if recorded is not None:
            candidates.append(recorded)
    return min(candidates, key=lambda item: (item.aic, _penalty_rank(item.alpha)))


def _record_fit(
    design: np.ndarray,
    response: np.ndarray,
    keep: np.ndarray,
    center: np.ndarray,
    scale: np.ndarray,
    *,
    slope_on_standard: np.ndarray,
    intercept_on_standard: float,
    alpha: float,
    null: PenalisedFit | None,
) -> PenalisedFit | None:
    columns = design.shape[1]
    rows = response.shape[0]
    coef = np.zeros(columns)
    slope = slope_on_standard / scale[keep]
    if not np.all(np.isfinite(slope)) or not math.isfinite(intercept_on_standard):
        return null
    coef[keep] = slope
    intercept = intercept_on_standard - float(center[keep] @ slope)
    fitted = design @ coef + intercept
    rss = float(np.sum((response - fitted) ** 2))
    df = 1 + int(np.sum(np.abs(coef) > _COEF_TOLERANCE))
    if not math.isfinite(rss) or df >= rows:
        return null
    if rss <= _RSS_FLOOR:
        aic = float("-inf")
    else:
        aic = rows * math.log(rss / rows) + 2.0 * df
    chosen = PenalisedFit(
        coef=coef,
        intercept=intercept,
        alpha=alpha,
        df=df,
        aic=aic,
        column_center=center.copy(),
        column_scale=scale.copy(),
        rows=int(rows),
    )
    if null is not None:
        null_key = (null.aic, _penalty_rank(null.alpha))
        chosen_key = (chosen.aic, _penalty_rank(chosen.alpha))
        if null_key <= chosen_key:
            return null
    return chosen


def _fit_lars(
    design: np.ndarray,
    response: np.ndarray,
    keep: np.ndarray,
    center: np.ndarray,
    scale: np.ndarray,
    null: PenalisedFit,
    standardised: np.ndarray,
) -> PenalisedFit:
    rows, kept = standardised.shape
    noise_variance = None
    if rows <= kept + 1:
        variance = float(np.var(response, ddof=1))
        if not np.isfinite(variance) or variance <= _RSS_FLOOR:
            return null
        noise_variance = variance
    estimator = LassoLarsIC(
        criterion="aic",
        fit_intercept=True,
        precompute=True,
        max_iter=max(kept, 500),
        noise_variance=noise_variance,
    )
    try:
        estimator.fit(standardised, response)
    except (ValueError, np.linalg.LinAlgError):
        return null
    recorded = _record_fit(
        design,
        response,
        keep,
        center,
        scale,
        slope_on_standard=np.asarray(estimator.coef_, dtype=float),
        intercept_on_standard=float(estimator.intercept_),
        alpha=float(estimator.alpha_),
        null=null,
    )
    return null if recorded is None else recorded


def _elastic_net(l1_ratio: float) -> ElasticNet:
    return ElasticNet(
        l1_ratio=l1_ratio,
        fit_intercept=True,
        max_iter=8000,
        tol=1e-4,
        warm_start=True,
        selection="cyclic",
    )


def _null_fit(response: np.ndarray, columns: int, center: np.ndarray, scale: np.ndarray) -> PenalisedFit:
    rows = int(response.shape[0])
    mean = float(np.mean(response)) if rows else 0.0
    rss = float(np.sum((response - mean) ** 2)) if rows else 0.0
    if rows < 2 or rss <= _RSS_FLOOR:
        aic = 0.0 if rows < 2 else float("-inf")
    else:
        aic = rows * math.log(rss / rows) + 2.0
    return PenalisedFit(
        coef=np.zeros(columns),
        intercept=mean,
        alpha=None,
        df=1 if rows else 0,
        aic=aic,
        column_center=center,
        column_scale=scale,
        rows=rows,
    )


def _cache_key(
    design: np.ndarray,
    response: np.ndarray,
    alphas: tuple[float, ...],
    l1_ratio: float,
) -> bytes:
    digest = hashlib.sha256()
    digest.update(np.ascontiguousarray(design, dtype=np.float64).tobytes())
    digest.update(np.ascontiguousarray(response, dtype=np.float64).tobytes())
    digest.update(repr((tuple(float(alpha) for alpha in alphas), float(l1_ratio), design.shape)).encode())
    return digest.digest()


def _penalty_rank(alpha: float | None) -> float:
    """Ties keep the stronger penalty. The intercept-only fit is the strongest."""

    if alpha is None:
        return float("-inf")
    return -float(alpha)
