"""Exception types raised by the ingestion worker."""

from __future__ import annotations


class SourceError(Exception):
    """A data source could not be reached or returned an unusable response."""


class RetryableSourceError(SourceError):
    """A transient source failure that is worth retrying."""


class DataValidationError(Exception):
    """Fetched data violates a structural rule and must not be stored."""


class VintageConflictError(Exception):
    """A stored vintage has a different value than the source now reports for it."""
