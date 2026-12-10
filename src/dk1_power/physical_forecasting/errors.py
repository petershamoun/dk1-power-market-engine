"""Errors for day-ahead physical forecasting. They are not warehouse errors."""


class PhysicalForecastError(Exception):
    """The physical forecast could not be built from the local inputs."""


class DependencyNotLocked(PhysicalForecastError):
    """A model rung needs a package this change does not add to the lockfile."""
