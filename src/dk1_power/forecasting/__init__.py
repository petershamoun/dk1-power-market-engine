"""Point-in-time price-history forecasts for DK1.

This package builds forecast origins, selects vintages as of an origin, and
runs chronological price-history benchmarks. It does not acquire weather,
forecast physical generation, reconcile a hierarchy, or serve an API.
Day-ahead renewable and consumption volumes are estimated in
`dk1_power.physical_forecasting`.
"""

from dk1_power.forecasting.origin import ORIGIN_RULE_ID, delivery_horizon

__all__ = ["ORIGIN_RULE_ID", "delivery_horizon"]
