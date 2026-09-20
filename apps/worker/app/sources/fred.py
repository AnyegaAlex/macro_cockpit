"""FRED / ALFRED adapter.

Requests the full real-time range (1776-07-04 to 9999-12-31) so that every
observation comes back once per distinct value with the date that value first
became known (realtime_start). realtime_start is stored as vintage_date.

Do not use a narrower realtime_start for incremental fetches. FRED clips
realtime_start to the requested window, which would store a fake vintage date
for values that were already known earlier. See docs/sources/fred.md.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.core.errors import DataValidationError, RetryableSourceError, SourceError
from app.quality.validators import validate_rows
from app.sources.base import Observation, ParsedRow, ParsedSeries, Source

DEFAULT_BASE_URL = "https://api.stlouisfed.org/fred"
REALTIME_START = "1776-07-04"
REALTIME_END = "9999-12-31"
MAX_PAGE_LIMIT = 100_000


class FredSource(Source):
    """Reads observations with vintages from the FRED API."""

    source_id = "fred"

    def __init__(
        self,
        *,
        api_key: str,
        client: httpx.AsyncClient,
        base_url: str = DEFAULT_BASE_URL,
        page_limit: int = MAX_PAGE_LIMIT,
        max_attempts: int = 4,
        retry_wait_seconds: float = 2.0,
    ) -> None:
        if not api_key:
            raise ValueError("FRED api_key is empty")
        if not 1 <= page_limit <= MAX_PAGE_LIMIT:
            raise ValueError(f"page_limit must be between 1 and {MAX_PAGE_LIMIT}")
        self._api_key = api_key
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._page_limit = page_limit
        self._max_attempts = max_attempts
        self._retry_wait_seconds = retry_wait_seconds

    async def fetch(self, source_code: str) -> list[dict[str, Any]]:
        """Fetch all pages of observations for one series code."""
        pages: list[dict[str, Any]] = []
        expected: int | None = None
        offset = 0
        while True:
            page = await self._get_page(source_code, offset)
            observations = page.get("observations")
            count = page.get("count")
            if not isinstance(observations, list) or not isinstance(count, int):
                raise SourceError(
                    f"FRED response for {source_code} is missing observations or count"
                )
            if expected is None:
                expected = count
            elif count != expected:
                raise SourceError(f"FRED count for {source_code} changed while paging")
            pages.append(page)
            offset += len(observations)
            if offset >= expected:
                return pages
            if not observations:
                raise SourceError(f"FRED returned an empty page for {source_code} before count")

    async def _get_page(self, source_code: str, offset: int) -> dict[str, Any]:
        retrying = AsyncRetrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=wait_exponential(multiplier=self._retry_wait_seconds, max=30),
            retry=retry_if_exception_type(RetryableSourceError),
            reraise=True,
        )
        async for attempt in retrying:
            with attempt:
                return await self._request_page(source_code, offset)
        raise SourceError("unreachable")  # pragma: no cover

    async def _request_page(self, source_code: str, offset: int) -> dict[str, Any]:
        params = {
            "series_id": source_code,
            "api_key": self._api_key,
            "file_type": "json",
            "realtime_start": REALTIME_START,
            "realtime_end": REALTIME_END,
            "sort_order": "asc",
            "limit": str(self._page_limit),
            "offset": str(offset),
        }
        try:
            response = await self._client.get(
                f"{self._base_url}/series/observations", params=params
            )
        except httpx.TransportError as exc:
            # The exception text can contain the request URL, which includes the API key.
            raise RetryableSourceError(
                f"FRED transport error for {source_code}: {type(exc).__name__}"
            ) from None
        status = response.status_code
        if status == 429 or status >= 500:
            raise RetryableSourceError(f"FRED returned HTTP {status} for {source_code}")
        if status >= 400:
            raise SourceError(
                f"FRED returned HTTP {status} for {source_code}: {_error_message(response)}"
            )
        try:
            body = response.json()
        except ValueError:
            raise SourceError(f"FRED returned invalid JSON for {source_code}") from None
        if not isinstance(body, dict):
            raise SourceError(f"FRED returned an unexpected JSON shape for {source_code}")
        return body

    def parse(self, source_code: str, payload: list[dict[str, Any]]) -> ParsedSeries:
        """Convert FRED pages to typed rows. A value of "." means missing and is skipped."""
        rows: list[ParsedRow] = []
        fetched = 0
        skipped = 0
        for page in payload:
            for item in page["observations"]:
                fetched += 1
                try:
                    obs_date = date.fromisoformat(item["date"])
                    vintage_date = date.fromisoformat(item["realtime_start"])
                    raw_value = item["value"]
                except (KeyError, TypeError, ValueError):
                    raise DataValidationError(
                        f"{source_code}: malformed observation at position {fetched}"
                    ) from None
                if not isinstance(raw_value, str):
                    raise DataValidationError(
                        f"{source_code}: non-string value at position {fetched}"
                    )
                if raw_value == ".":
                    skipped += 1
                    continue
                try:
                    value = Decimal(raw_value)
                except InvalidOperation:
                    raise DataValidationError(
                        f"{source_code}: unparsable value {raw_value!r} at position {fetched}"
                    ) from None
                if not value.is_finite():
                    raise DataValidationError(
                        f"{source_code}: non-finite value {raw_value!r} at position {fetched}"
                    )
                rows.append(ParsedRow(obs_date=obs_date, vintage_date=vintage_date, value=value))
        return ParsedSeries(rows=tuple(rows), rows_fetched=fetched, rows_skipped_missing=skipped)

    def validate(self, source_code: str, parsed: ParsedSeries, today: date) -> None:
        """Apply the shared structural rules."""
        validate_rows(source_code, parsed.rows, today=today)

    def to_observations(self, series_id: str, parsed: ParsedSeries) -> list[Observation]:
        """Attach the internal series id and drop exact duplicate rows."""
        unique = dict.fromkeys(parsed.rows)
        return [
            Observation(
                series_id=series_id,
                obs_date=row.obs_date,
                vintage_date=row.vintage_date,
                value=row.value,
            )
            for row in unique
        ]


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return "no error message"
    if isinstance(body, dict):
        message = body.get("error_message")
        if isinstance(message, str):
            return message[:200]
    return "no error message"
