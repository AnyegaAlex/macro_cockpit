"""FRED / ALFRED adapter with incremental, checkpointable vintage batches.

The adapter discovers vintage dates and requests only vintages newer than the
last committed cursor. Observation batches use output_type=3 so FRED returns
new and revised observations for the selected vintages, not a repeated history.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.core.errors import DataValidationError, RetryableSourceError, SourceError
from app.quality.validators import validate_rows
from app.sources.base import Observation, ParsedRow, ParsedSeries, Source, SourceBatch

DEFAULT_BASE_URL = "https://api.stlouisfed.org/fred"
MAX_PAGE_LIMIT = 100_000
VINTAGE_DATES_PAGE_LIMIT = 10_000
# Smaller batches limit the size and duration of historical backfill requests.
MAX_VINTAGE_DATES_PER_REQUEST = 20
# DFF remains single-vintage pending its independent timeout investigation.
SINGLE_VINTAGE_SERIES = frozenset({"DFF"})
# Keep narrow pages for all three long-running daily series.
SMALL_OBSERVATION_PAGE_SERIES = frozenset({"DFF", "DGS5", "DGS10"})
SMALL_OBSERVATION_PAGE_LIMIT = 1_000
# FRED's first DFF vintage is an unusually large historical snapshot. Its
# observation-date partitions are fetched as one parent batch and committed
# together by the existing ingestion transaction.
DFF_INITIAL_VINTAGE_DATE = "2005-06-28"
DFF_INITIAL_OBSERVATION_START = date(1954, 7, 1)
DFF_INITIAL_OBSERVATION_END = date(2005, 6, 28)
logger = logging.getLogger(__name__)


class FredSource(Source):
    """Reads FRED observations with their original ALFRED vintage dates."""

    source_id = "fred"
    supports_incremental_sync = True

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
        vintage_batch_size: int = MAX_VINTAGE_DATES_PER_REQUEST,
    ) -> None:
        if not api_key:
            raise ValueError("FRED api_key is empty")
        if not 1 <= page_limit <= MAX_PAGE_LIMIT:
            raise ValueError(f"page_limit must be between 1 and {MAX_PAGE_LIMIT}")
        if not 1 <= vintage_batch_size <= MAX_VINTAGE_DATES_PER_REQUEST:
            raise ValueError(
                f"vintage_batch_size must be between 1 and {MAX_VINTAGE_DATES_PER_REQUEST}"
            )
        self._api_key = api_key
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._page_limit = page_limit
        self._vintage_batch_size = vintage_batch_size
        self._max_attempts = max_attempts
        self._retry_wait_seconds = retry_wait_seconds
        if min_request_interval_seconds < 0:
            raise ValueError("min_request_interval_seconds cannot be negative")
        self._min_request_interval_seconds = min_request_interval_seconds
        self._request_lock = asyncio.Lock()
        self._next_request_at = 0.0

    async def fetch(self, source_code: str) -> list[dict[str, Any]]:
        """Fetch all vintages for callers that explicitly request a complete payload."""
        pages: list[dict[str, Any]] = []
        async for batch in self.iter_batches(source_code):
            pages.extend(await batch.fetch())
        return pages

    async def iter_batches(
        self, source_code: str, cursor: dict[str, Any] | None = None
    ) -> AsyncIterator[SourceBatch]:
        """Yield independently fetchable batches after the last committed vintage."""
        last_vintage_date: date | None = None
        if cursor and cursor.get("last_vintage_date") is not None:
            try:
                last_vintage_date = date.fromisoformat(str(cursor["last_vintage_date"]))
            except ValueError:
                raise SourceError(
                    f"Stored FRED vintage cursor is invalid for {source_code}"
                ) from None

        vintage_dates = await self._fetch_vintage_dates(
            source_code,
            realtime_start=last_vintage_date.isoformat() if last_vintage_date else None,
        )
        new_vintage_dates = [
            value
            for value in vintage_dates
            if last_vintage_date is None or date.fromisoformat(value) > last_vintage_date
        ]
        if not new_vintage_dates and last_vintage_date is None:
            raise SourceError(f"FRED returned no vintage dates for {source_code}")

        batch_size = 1 if source_code in SINGLE_VINTAGE_SERIES else self._vintage_batch_size
        for start in range(0, len(new_vintage_dates), batch_size):
            batch_dates = new_vintage_dates[start : start + batch_size]

            async def load(batch: list[str] = batch_dates) -> list[dict[str, Any]]:
                return await self._fetch_observation_batch(source_code, batch)

            yield SourceBatch(
                batch_key=f"fred-vintages:{batch_dates[0]}:{batch_dates[-1]}",
                cursor_after={"last_vintage_date": batch_dates[-1]},
                fetch=load,
            )

    async def _fetch_vintage_dates(
        self, source_code: str, *, realtime_start: str | None = None
    ) -> list[str]:
        """Read and validate vintage dates, optionally from an inclusive lower boundary."""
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
            if realtime_start is not None:
                params["realtime_start"] = realtime_start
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
        if source_code == "DFF" and vintage_dates == [DFF_INITIAL_VINTAGE_DATE]:
            return await self._fetch_dff_initial_vintage(vintage_dates[0])

        pages: list[dict[str, Any]] = []
        expected: int | None = None
        offset = 0
        page_limit = (
            min(self._page_limit, SMALL_OBSERVATION_PAGE_LIMIT)
            if source_code in SMALL_OBSERVATION_PAGE_SERIES
            else self._page_limit
        )
        while True:
            params = {
                "series_id": source_code,
                "api_key": self._api_key,
                "file_type": "json",
                "output_type": "3",
                "vintage_dates": ",".join(vintage_dates),
                "sort_order": "asc",
                "limit": str(page_limit),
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
            if count == 0 and observations:
                raise SourceError(f"FRED returned observations with count zero for {source_code}")
            if (
                not observations
                and offset > 0
                and source_code in {"DGS5", "DGS10"}
                and page.get("offset") == offset
                and pages
            ):
                # For these sparse output_type=3 responses, FRED's count can
                # remain at the full series observation count after all new
                # and revised rows have been paged. A correctly offset empty
                # page marks the end of that sparse result set.
                logger.info(
                    "FRED sparse vintage results exhausted before reported count",
                    extra={
                        "series_id": source_code,
                        "vintage_dates": vintage_dates,
                        "request_offset": offset,
                        "response_offset": page.get("offset"),
                        "request_limit": page_limit,
                        "reported_count": count,
                        "returned_observation_count": 0,
                        "previously_returned_observation_count": offset,
                    },
                )
                return pages
            if source_code in {"DGS5", "DGS10"} and "2006-02-03" in vintage_dates:
                logger.info(
                    "FRED targeted vintage response",
                    extra={
                        "series_id": source_code,
                        "vintage_dates": vintage_dates,
                        "response_body": page,
                    },
                )
            sentinel_empty = self._is_known_empty_vintage_sentinel(
                source_code, observations, count=count, vintage_dates=vintage_dates
            )
            if sentinel_empty:
                normalized = []
            else:
                try:
                    normalized = self._normalize_vintage_matrix(
                        source_code, observations, vintage_dates=vintage_dates
                    )
                except SourceError as exc:
                    if source_code in {"DGS5", "DGS10"}:
                        prefix = (
                            f"_{source_code}_" if source_code[:1].isdigit() else f"{source_code}_"
                        )
                        requested_columns = {
                            f"{prefix}{value.replace('-', '')}" for value in vintage_dates
                        }
                        observed_columns = sorted(
                            {
                                key
                                for row in observations
                                if isinstance(row, dict)
                                for key in row
                                if isinstance(key, str) and key.startswith(prefix)
                            }
                        )
                        offending_rows: list[dict[str, Any]] = []
                        for row_index, row in enumerate(observations):
                            reasons: list[str] = []
                            if not isinstance(row, dict) or not isinstance(row.get("date"), str):
                                reasons.append("malformed row or missing observation date")
                            else:
                                unexpected_columns = [
                                    key
                                    for key in row
                                    if isinstance(key, str)
                                    and key.startswith(prefix)
                                    and key not in requested_columns
                                ]
                                if unexpected_columns:
                                    reasons.append("unexpected vintage column")
                            if reasons:
                                offending_rows.append(
                                    {"row_index": row_index, "reasons": reasons, "row": row}
                                )
                        logger.error(
                            "FRED vintage matrix normalization failed",
                            extra={
                                "series_id": source_code,
                                "vintage_dates": vintage_dates,
                                "request_offset": offset,
                                "request_limit": page_limit,
                                "response_count": count,
                                "requested_vintage_columns": sorted(requested_columns),
                                "observed_vintage_columns": observed_columns,
                                "offending_rows": offending_rows,
                                "response_body": page,
                                "normalization_error": str(exc),
                            },
                        )
                    raise
            pages.append(
                {
                    "observations": normalized,
                    "_fred_count": count,
                    "_fred_empty_response": ((count == 0 and not observations) or sentinel_empty),
                    "_fred_sentinel_empty": sentinel_empty,
                }
            )
            offset += len(observations)
            if offset >= expected:
                return pages
            if not observations:
                raise SourceError(f"FRED returned an empty page for {source_code} before count")

    async def _fetch_dff_initial_vintage(self, vintage_date: str) -> list[dict[str, Any]]:
        """Fetch the oversized first DFF vintage in annual observation-date windows.

        All partitions belong to the original single-vintage SourceBatch. Nothing
        is returned to the ingestion pipeline until every window and page has
        been fetched and checked, so a failed partition cannot partially commit.
        """
        if vintage_date != DFF_INITIAL_VINTAGE_DATE:
            raise SourceError("DFF initial-vintage partitioning received an unexpected vintage")

        page_limit = min(self._page_limit, SMALL_OBSERVATION_PAGE_LIMIT)
        combined_observations: list[dict[str, Any]] = []
        expected_total = 0
        partition_start = DFF_INITIAL_OBSERVATION_START

        while partition_start <= DFF_INITIAL_OBSERVATION_END:
            partition_end = min(date(partition_start.year, 12, 31), DFF_INITIAL_OBSERVATION_END)
            expected_count: int | None = None
            offset = 0
            partition_rows = 0

            while True:
                params = {
                    "series_id": "DFF",
                    "api_key": self._api_key,
                    "file_type": "json",
                    "output_type": "3",
                    "vintage_dates": vintage_date,
                    "observation_start": partition_start.isoformat(),
                    "observation_end": partition_end.isoformat(),
                    "sort_order": "asc",
                    "limit": str(page_limit),
                    "offset": str(offset),
                }
                page = await self._get_json("series/observations", params, "DFF")
                observations = page.get("observations")
                count = page.get("count")
                response_offset = page.get("offset")
                if not isinstance(observations, list) or not isinstance(count, int):
                    raise SourceError(
                        "FRED DFF initial-vintage partition is missing observations or count"
                    )
                if count < 0 or (count == 0 and observations):
                    raise SourceError("FRED returned an invalid count for the DFF initial vintage")
                if expected_count is None:
                    expected_count = count
                elif count != expected_count:
                    raise SourceError("FRED DFF partition count changed while paging")
                if response_offset != offset:
                    raise SourceError(
                        "FRED DFF partition response offset did not match the request"
                    )
                if len(observations) > page_limit:
                    raise SourceError("FRED DFF partition exceeded the requested page limit")

                for raw_row in observations:
                    if not isinstance(raw_row, dict) or not isinstance(raw_row.get("date"), str):
                        raise SourceError("FRED returned a malformed DFF partition observation")
                    try:
                        raw_observation_date = date.fromisoformat(raw_row["date"])
                    except ValueError:
                        raise SourceError(
                            "FRED returned an invalid DFF partition observation date"
                        ) from None
                    if not partition_start <= raw_observation_date <= partition_end:
                        raise SourceError(
                            "FRED returned a DFF observation outside its requested partition"
                        )

                normalized = self._normalize_vintage_matrix(
                    "DFF", observations, vintage_dates=[vintage_date]
                )
                if len(normalized) != len(observations):
                    raise SourceError(
                        "FRED omitted the requested vintage value from a DFF initial-vintage row"
                    )
                for row in normalized:
                    observation_date = date.fromisoformat(row["date"])
                    if not partition_start <= observation_date <= partition_end:
                        raise SourceError(
                            "FRED returned a DFF observation outside its requested partition"
                        )
                    if row["realtime_start"] != vintage_date:
                        raise SourceError(
                            "FRED returned an unexpected vintage for the DFF initial vintage"
                        )
                combined_observations.extend(normalized)
                partition_rows += len(observations)
                offset += len(observations)

                if offset >= expected_count:
                    break
                if not observations:
                    raise SourceError(
                        "FRED returned an empty DFF partition page before its reported count"
                    )

            if partition_rows != expected_count:
                raise SourceError("FRED DFF partition rows did not reconcile to its reported count")
            expected_total += expected_count
            partition_start = partition_end.fromordinal(partition_end.toordinal() + 1)

        keys = [(row["date"], row["realtime_start"]) for row in combined_observations]
        if len(keys) != len(set(keys)):
            raise SourceError(
                "FRED DFF initial-vintage partitions contain duplicate observation keys"
            )
        if len(combined_observations) != expected_total:
            raise SourceError(
                "FRED DFF initial-vintage combined rows did not reconcile to partition counts"
            )

        return [
            {
                "observations": combined_observations,
                "_fred_count": expected_total,
                "_fred_empty_response": expected_total == 0,
                "_fred_sentinel_empty": False,
            }
        ]

    @staticmethod
    def _is_known_empty_vintage_sentinel(
        source_code: str,
        observations: list[Any],
        *,
        count: int,
        vintage_dates: list[str],
    ) -> bool:
        """Recognize the exact placeholder-only response observed from FRED.

        FRED returned one sentinel row for DGS5/DGS10 at vintage 2006-02-03:
        date 1982-12-31 and that vintage column set to ".". The sentinel can
        appear inside a multi-vintage request, so match its exact row while
        allowing other requested vintages in the same batch. All other response
        shapes go through normal matrix validation.
        """
        if source_code not in {"DGS5", "DGS10"} or count != 1:
            return False
        if "2006-02-03" not in vintage_dates or len(observations) != 1:
            return False
        vintage_column = f"{source_code}_20060203"
        return bool(
            observations[0]
            == {
                "date": "1982-12-31",
                vintage_column: ".",
            }
        )

    @staticmethod
    def _normalize_vintage_matrix(
        source_code: str,
        observations: list[Any],
        *,
        vintage_dates: list[str],
    ) -> list[dict[str, Any]]:
        """Convert FRED output_type=3 wide rows to exact-date tall observations."""
        prefix = f"_{source_code}_" if source_code[:1].isdigit() else f"{source_code}_"
        requested_columns = {f"{prefix}{value.replace('-', '')}" for value in vintage_dates}
        normalized: list[dict[str, Any]] = []
        for row in observations:
            if not isinstance(row, dict) or not isinstance(row.get("date"), str):
                raise SourceError(f"FRED returned a malformed vintage matrix row for {source_code}")
            observation_date = row["date"]
            try:
                date.fromisoformat(observation_date)
            except ValueError:
                raise SourceError(
                    f"FRED returned an invalid observation date for {source_code}"
                ) from None

            unexpected_columns = [
                key for key in row if key.startswith(prefix) and key not in requested_columns
            ]
            if unexpected_columns:
                raise SourceError(
                    f"FRED vintage matrix row for {source_code} has an invalid vintage column"
                )

            # output_type=3 includes observation dates whose values were not
            # revised on this vintage, but omits the vintage column for those
            # rows. They are valid matrix rows and contribute no observation.
            for key, value in row.items():
                if key not in requested_columns:
                    continue
                vintage_token = key[len(prefix) :]
                if len(vintage_token) != 8 or not vintage_token.isdigit():
                    raise SourceError(f"FRED returned an invalid vintage column for {source_code}")
                try:
                    vintage_date = datetime.strptime(vintage_token, "%Y%m%d").date()
                except ValueError:
                    raise SourceError(
                        f"FRED returned an invalid vintage date for {source_code}"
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

        request_started = time.monotonic()
        request_metadata = {
            "endpoint": endpoint,
            "series_id": source_code,
            "vintage_count": len(params.get("vintage_dates", "").split(","))
            if params.get("vintage_dates")
            else 0,
            "limit": int(params["limit"]) if "limit" in params else None,
            "offset": int(params["offset"]) if "offset" in params else None,
            "observation_start": params.get("observation_start"),
            "observation_end": params.get("observation_end"),
        }
        try:
            response = await self._client.get(f"{self._base_url}/{endpoint}", params=params)
        except httpx.TransportError as exc:
            # Never log request params or exception text: both can expose the API key.
            logger.warning(
                "FRED request failed",
                extra={
                    **request_metadata,
                    "elapsed_seconds": round(time.monotonic() - request_started, 3),
                    "error_type": type(exc).__name__,
                },
            )
            raise RetryableSourceError(
                f"FRED transport error for {source_code}: {type(exc).__name__}"
            ) from None
        logger.info(
            "FRED request completed",
            extra={
                **request_metadata,
                "status_code": response.status_code,
                "response_bytes": len(response.content),
                "elapsed_seconds": round(time.monotonic() - request_started, 3),
            },
        )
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
        valid_empty_response = bool(payload) and all(
            page.get("_fred_empty_response") is True
            and not page.get("observations")
            and (
                (page.get("_fred_count") == 0 and page.get("_fred_sentinel_empty") is not True)
                or (page.get("_fred_count") == 1 and page.get("_fred_sentinel_empty") is True)
            )
            for page in payload
        )
        return ParsedSeries(
            rows=tuple(rows),
            rows_fetched=fetched,
            rows_skipped_missing=skipped,
            valid_empty_response=valid_empty_response,
        )

    def validate(self, source_code: str, parsed: ParsedSeries, today: date) -> None:
        """Apply shared rules, allowing only explicitly validated empty FRED responses."""
        validate_rows(
            source_code,
            parsed.rows,
            today=today,
            allow_empty=(
                parsed.valid_empty_response
                and parsed.rows_fetched == 0
                and parsed.rows_skipped_missing == 0
            ),
        )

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
