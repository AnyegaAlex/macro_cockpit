"""Common interface for data source adapters.

An adapter turns one source series into immutable observation rows in four steps:
fetch (network), parse (raw payload to typed rows), validate (structural rules),
to_observations (attach the internal series id). The pipeline only knows this interface.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any


@dataclass(frozen=True, slots=True)
class ParsedRow:
    """One value as known from vintage_date onward."""

    obs_date: date
    vintage_date: date
    value: Decimal


@dataclass(frozen=True, slots=True)
class ParsedSeries:
    """Typed rows for one series plus counters for what was dropped."""

    rows: tuple[ParsedRow, ...]
    rows_fetched: int
    rows_skipped_missing: int
    rows_skipped_future: int = 0
    valid_empty_response: bool = False


@dataclass(frozen=True, slots=True)
class Observation:
    """A row ready to insert into the observation table."""

    series_id: str
    obs_date: date
    vintage_date: date
    value: Decimal


@dataclass(frozen=True, slots=True)
class SourceBatch:
    """One independently fetchable and checkpointable unit of source data."""

    batch_key: str
    cursor_after: dict[str, Any]
    fetch: Callable[[], Awaitable[list[dict[str, Any]]]]


class Source(ABC):
    """Adapter. Incremental providers can expose multiple durable fetch batches."""

    source_id: str
    vintage_method: str = "provider"
    supports_incremental_sync: bool = False

    @abstractmethod
    async def fetch(self, source_code: str) -> list[dict[str, Any]]:
        """Download every page of raw payload for one series."""

    async def iter_batches(
        self, source_code: str, cursor: dict[str, Any] | None = None
    ) -> AsyncIterator[SourceBatch]:
        """Yield one batch for providers that do not yet expose incremental cursors."""

        async def load() -> list[dict[str, Any]]:
            return await self.fetch(source_code)

        yield SourceBatch(batch_key="full", cursor_after=cursor or {}, fetch=load)

    @abstractmethod
    def parse(self, source_code: str, payload: list[dict[str, Any]]) -> ParsedSeries:
        """Convert raw pages to typed rows. Raise DataValidationError on malformed input."""

    @abstractmethod
    def validate(self, source_code: str, parsed: ParsedSeries, today: date) -> None:
        """Raise DataValidationError if the parsed rows must not be stored."""

    @abstractmethod
    def to_observations(self, series_id: str, parsed: ParsedSeries) -> list[Observation]:
        """Attach the internal series id and drop exact duplicates."""
