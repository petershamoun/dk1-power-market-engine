"""Cross-market description and point-in-time price features.

Empirical tables describe realised auction prices. Forecast features use only
prices whose reconstructed auction clock is at or before the 11:00 origin.
This package does not estimate a forecasting model.
"""

from cross_market.catalog import FEATURE_SET_ID, INFORMATION_SETS

__all__ = ["FEATURE_SET_ID", "INFORMATION_SETS"]
