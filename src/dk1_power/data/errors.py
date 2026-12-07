"""Structured errors for Energinet access, schema checks, and ingestion."""


class Dk1Error(Exception):
    """Base error for the data package."""


class EnerginetError(Dk1Error):
    """The Energinet API request did not yield a usable JSON document."""


class InvalidJsonError(EnerginetError):
    """The HTTP body was not a JSON object."""


class ResponseShapeError(EnerginetError):
    """JSON parsed, but it was not the expected response envelope."""


class PermanentHttpError(EnerginetError):
    """A non-retryable HTTP 4xx response."""

    def __init__(self, message: str, *, status_code: int, path: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.path = path


class TransientHttpError(EnerginetError):
    """Transient failures remained after the retry policy was exhausted."""

    def __init__(self, message: str, *, status_code: int | None, path: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.path = path


class IncompleteRequestError(EnerginetError):
    """The request stopped because the retry budget could not be met.

    This is not an empty dataset. A 429 response is never reported as no data.
    """

    def __init__(self, message: str, *, status_code: int | None = None, path: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.path = path


class PaginationError(Dk1Error):
    """Pagination stopped before a complete result could be established."""

    def __init__(
        self,
        message: str,
        *,
        records: list[dict[str, object]] | None = None,
        pages: list[dict[str, int]] | None = None,
    ) -> None:
        super().__init__(message)
        self.records = records or []
        self.pages = pages or []


class SchemaError(Dk1Error):
    """Metadata or records are incompatible with the dataset contract."""


class IneligibleFeatureError(Dk1Error):
    """A forecast column is not eligible for the proposed pre-gate model."""
