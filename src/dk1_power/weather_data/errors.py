"""Errors for regional GFS acquisition. They are not Energinet errors."""


class WeatherError(Exception):
    """Base error for the weather archive."""


class PlanError(WeatherError):
    """The requested delivery window cannot be planned."""


class GridError(WeatherError):
    """The returned coordinates are not the DK1 regional grid."""


class MissingVariableError(WeatherError):
    """A requested meteorological variable was not in the archive response."""


class RunUnavailableError(WeatherError):
    """The archive does not contain this initialisation."""

    def __init__(self, message: str, *, init_time_utc: str) -> None:
        super().__init__(message)
        self.init_time_utc = init_time_utc


class TransferBudgetError(WeatherError):
    """Continuing would exceed the configured transfer budget."""


class RetryableReadError(WeatherError):
    """A transient read failed and may be tried again."""


class PartialFileError(WeatherError):
    """A snapshot file was left incomplete and was not published."""


class ChecksumError(WeatherError):
    """A stored file does not match its manifest checksum."""
