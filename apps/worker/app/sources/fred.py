"""FRED / ALFRED adapter.

Fetch actual series vintage dates first, then request new/revised observations
in bounded batches using FRED's vintage_dates parameter and output_type=3.
FRED returns a wide matrix with one dynamically named column per vintage.
Those column names carry the exact vintage date and are normalized to the
worker's tall observation format before parsing.

Do not split requests into realtime_start/realtime_end windows: FRED can clip
realtime_start to the requested window and create false vintage dates.
"""

from __future__ import annotations

import asyncio
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.core.errors import DataValidationError, RetryableSourceError, SourceError
from app.quality.validators import validate_rows
from app.sources.base import Observation, ParsedRow, ParsedSeries, Source

DEFAULT_BASE_URL = "https://api.stlouisfed.org/fred"
MAX_PAGE_LIMIT = 100_000
VINTAGE_DATES_PAGE_LIMIT = 10_000
# Stay well below FRED's 2,000-date JSON ceiling and avoid oversized GET URLs.
MAX_VINTAGE_DATES_PER_REQUEST = 100


class FredSource(Source):
    """Reads FRED observations with their original ALFRED vintage dates."""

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
        min_request_interval_seconds: float = 0.6,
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
        if min_request_interval_seconds < 0:
            raise ValueError("min_request_interval_seconds cannot be negative")
        self._min_request_interval_seconds = min_request_interval_seconds
        self._request_lock = asyncio.Lock()
        self._next_request_at = 0.0

    async def fetch(self, source_code: str) -> list[dict[str, Any]]:
        """Fetch every vintage in bounded batches, preserving original dates."""
        vintage_dates = await self._fetch_vintage_dates(source_code)
        if not vintage_dates:
            raise SourceError(f"FRED returned no vintage dates for {source_code}")

        pages: list[dict[str, Any]] = []
        for start in range(0, len(vintage_dates), MAX_VINTAGE_DATES_PER_REQUEST):
            batch = vintage_dates[start : start + MAX_VINTAGE_DATES_PER_REQUEST]
            pages.extend(await self._fetch_observation_batch(source_code, batch))
        return pages

    async def _fetch_vintage_dates(self, source_code: str) -> list[str]:
        """Read and validate the complete ordered vintage-date list."""
        vintage_dates: list[str] = []
        expected: int | None = None
        offset = 0
        while True:
            params = {
                "series_id": source_code,
                "api_key": self._api_key,
                "file_type": "json",
                "sort_order": "asc",
                "limit": str(VINTAGE_DATES_PAGE_LIMIT),
                "offset": str(offset),
            }
            page = await self._get_json("series/vintagedates", params, source_code)
            values = page.get("vintage_dates")
            count = page.get("count")
            if not isinstance(values, list) or not isinstance(count, int):
                raise SourceError(
                    f"FRED vintage-date response for {source_code} is missing "
                    "vintage_dates or count"
                )
            if expected is None:
                expected = count
            elif count != expected:
                raise SourceError(f"FRED vintage-date count for {source_code} changed while paging")
            for value in values:
                if not isinstance(value, str):
                    raise SourceError(f"FRED returned an invalid vintage date for {source_code}")
                try:
                    date.fromisoformat(value)
                except ValueError:
                    raise SourceError(
                        f"FRED returned an invalid vintage date for {source_code}"
                    ) from None
                vintage_dates.append(value)
            offset += len(values)
            if offset >= expected:
                return vintage_dates
            if not values:
                raise SourceError(
                    f"FRED returned an empty vintage-date page for {source_code} before count"
                )

    async def _fetch_observation_batch(
        self, source_code: str, vintage_dates: list[str]
    ) -> list[dict[str, Any]]:
        """Fetch and normalize all pages for one bounded vintage-date batch."""
        pages: list[dict[str, Any]] = []
        expected: int | None = None
        offset = 0
        while True:
            params = {
                "series_id": source_code,
                "api_key": self._api_key,
                "file_type": "json",
                "output_type": "3",
                "vintage_dates": ",".join(vintage_dates),
                "sort_order": "asc",
                "limit": str(self._page_limit),
                "offset": str(offset),
            }
            page = await self._get_json("series/observations", params, source_code)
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
            pages.append(
                {"observations": self._normalize_vintage_matrix(source_code, observations)}
            )
            offset += len(observations)
            if offset >= expected:
                return pages
            if not observations:
                raise SourceError(f"FRED returned an empty page for {source_code} before count")

    @staticmethod
    def _normalize_vintage_matrix(
        source_code: str, observations: list[Any]
    ) -> list[dict[str, Any]]:
        """Convert FRED output_type=3 wide rows to exact-date tall observations."""
        prefix = f"_{source_code}_" if source_code[:1].isdigit() else f"{source_code}_"
        normalized: list[dict[str, Any]] = []
        for row in observations:
            if not isinstance(row, dict) or not isinstance(row.get("date"), str):
                raise SourceError(f"FRED returned a malformed vintage matrix row for {source_code}")
            observation_date = row["date"]
            for key, value in row.items():
                if not key.startswith(prefix):
                    continue
                vintage_token = key[len(prefix) :]
                if len(vintage_token) != 8 or not vintage_token.isdigit():
                    raise SourceError(f"FRED returned an invalid vintage column for {source_code}")
                try:
                    vintage_date = datetime.strptime(vintage_token, "%Y%m%d").date()
                    date.fromisoformat(observation_date)
                except ValueError:
                    raise SourceError(
                        f"FRED returned an invalid observation or vintage date for {source_code}"
                    ) from None
                normalized.append(
                    {
                        "date": observation_date,
                        "realtime_start": vintage_date.isoformat(),
                        "value": value,
                    }
                )
        return normalized

    async def _get_json(
        self, endpoint: str, params: dict[str, str], source_code: str
    ) -> dict[str, Any]:
        retrying = AsyncRetrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=wait_exponential(multiplier=self._retry_wait_seconds, max=30),
            retry=retry_if_exception_type(RetryableSourceError),
            reraise=True,
        )
        async for attempt in retrying:
            with attempt:
                return await self._request_json(endpoint, params, source_code)
        raise SourceError("unreachable")  # pragma: no cover

    async def _request_json(
        self, endpoint: str, params: dict[str, str], source_code: str
    ) -> dict[str, Any]:
        async with self._request_lock:
            delay = self._next_request_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_request_at = time.monotonic() + self._min_request_interval_seconds

        try:
            response = await self._client.get(f"{self._base_url}/{endpoint}", params=params)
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
        """Convert normalized FRED rows to typed values; skip missing values."""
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
        """Attach the internal series id and drop exact duplicates across batches."""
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
