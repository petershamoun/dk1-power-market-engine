"""Day-ahead physical forecasts for DK1 renewable generation and consumption.

The package reads stored regional GFS runs and settlement labels. It does not
download data, reconcile the hierarchy, or report a fixture score as a DK1 result.
"""

__all__ = ["MODEL_FAMILY"]

MODEL_FAMILY = "phase2c-physical-1"
