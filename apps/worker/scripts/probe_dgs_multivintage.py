"""Read-only FRED probe comparing DGS5/DGS10 results across vintage batch sizes."""

from __future__ import annotations

import os
import sys
import time
from bisect import bisect_left
from datetime import date, datetime
from typing import Any

import httpx

BASE_URL = "https://api.stlouisfed.org/fred"
SERIES = ("DGS5", "DGS10")
BATCH_SIZES = (5, 10, 20)
VINTAGE_WINDOW_SIZE = 20
HISTORICAL_WINDOW_START = "2006-02-03"
VINTAGE_PAGE_LIMIT = 10_000
OBSERVATION_PAGE_LIMIT = 1_000
REQUEST_INTERVAL_SECONDS = 0.6


class ProbeError(RuntimeError):
    """Raised when the live FRED response fails structural or equivalence checks."""


class FredProbe:
    def __init__(self, api_key: str, client: httpx.Client) -> None:
        self._api_key = api_key
        self._client = client
        self._next_request_at = 0.0

    def _get_json(self, endpoint: str, params: dict[str, str], series_code: str) -> dict[str, Any]:
        delay = self._next_request_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._next_request_at = time.monotonic() + REQUEST_INTERVAL_SECONDS
        try:
            response = self._client.get(
                f"{BASE_URL}/{endpoint}",
                params={**params, "api_key": self._api_key, "file_type": "json"},
            )
        except httpx.TransportError as exc:
            raise ProbeError(
                f"FRED transport failure for {series_code}: {type(exc).__name__}"
            ) from None
        if response.status_code >= 400:
            raise ProbeError(f"FRED returned HTTP {response.status_code} for {series_code}")
        try:
            body = response.json()
        except ValueError:
            raise ProbeError(f"FRED returned invalid JSON for {series_code}") from None
        if not isinstance(body, dict):
            raise ProbeError(f"FRED returned an unexpected JSON shape for {series_code}")
        return body

    def vintage_dates(self, series_code: str) -> list[str]:
        dates: list[str] = []
        expected: int | None = None
        offset = 0
        while True:
            page = self._get_json(
                "series/vintagedates",
                {
                    "series_id": series_code,
                    "sort_order": "asc",
                    "limit": str(VINTAGE_PAGE_LIMIT),
                    "offset": str(offset),
                },
                series_code,
            )
            values = page.get("vintage_dates")
            count = page.get("count")
            if not isinstance(values, list) or not isinstance(count, int) or count < 0:
                raise ProbeError(f"Malformed vintage-date response for {series_code}")
            if expected is None:
                expected = count
            elif count != expected:
                raise ProbeError(f"Vintage-date count changed while paging {series_code}")
            for value in values:
                if not isinstance(value, str):
                    raise ProbeError(f"Invalid vintage date returned for {series_code}")
                try:
                    date.fromisoformat(value)
                except ValueError:
                    raise ProbeError(f"Invalid vintage date returned for {series_code}") from None
                dates.append(value)
            offset += len(values)
            if offset >= expected:
                return dates
            if not values:
                raise ProbeError(f"Empty vintage-date page before count for {series_code}")

    def observation_map(
        self, series_code: str, vintage_dates: list[str]
    ) -> tuple[dict[tuple[str, str], str], dict[str, int]]:
        prefix = f"{series_code}_"
        requested_columns = {f"{prefix}{value.replace('-', '')}" for value in vintage_dates}
        values: dict[tuple[str, str], str] = {}
        metrics = {"requests": 0, "pages": 0, "raw_rows": 0, "values": 0, "missing": 0}
        expected: int | None = None
        offset = 0

        while True:
            page = self._get_json(
                "series/observations",
                {
                    "series_id": series_code,
                    "output_type": "3",
                    "vintage_dates": ",".join(vintage_dates),
                    "sort_order": "asc",
                    "limit": str(OBSERVATION_PAGE_LIMIT),
                    "offset": str(offset),
                },
                series_code,
            )
            metrics["requests"] += 1
            observations = page.get("observations")
            count = page.get("count")
            if not isinstance(observations, list) or not isinstance(count, int) or count < 0:
                raise ProbeError(f"Malformed observation response for {series_code}")
            if page.get("offset") != offset:
                raise ProbeError(f"FRED returned an unexpected offset for {series_code}")
            if expected is None:
                expected = count
            elif count != expected:
                raise ProbeError(f"Observation count changed while paging {series_code}")

            if count == 0:
                if observations:
                    raise ProbeError(f"Non-empty response with zero count for {series_code}")
                break
            if not observations:
                if offset > 0 and metrics["pages"] > 0:
                    # DGS output_type=3 can exhaust sparse revised rows before
                    # FRED's reported count, as observed in production.
                    break
                raise ProbeError(f"Empty first observation page for {series_code}")

            metrics["pages"] += 1
            metrics["raw_rows"] += len(observations)
            for row in observations:
                if not isinstance(row, dict) or not isinstance(row.get("date"), str):
                    raise ProbeError(f"Malformed observation row for {series_code}")
                try:
                    observation_date = date.fromisoformat(row["date"])
                except ValueError:
                    raise ProbeError(f"Invalid observation date for {series_code}") from None
                for column, raw_value in row.items():
                    if not isinstance(column, str) or not column.startswith(prefix):
                        continue
                    if column not in requested_columns:
                        raise ProbeError(f"Unexpected vintage column returned for {series_code}")
                    token = column[len(prefix) :]
                    if len(token) != 8 or not token.isdigit():
                        raise ProbeError(f"Malformed vintage column returned for {series_code}")
                    try:
                        vintage_date = datetime.strptime(token, "%Y%m%d").date().isoformat()
                    except ValueError:
                        raise ProbeError(
                            f"Invalid vintage column returned for {series_code}"
                        ) from None
                    if not isinstance(raw_value, str):
                        raise ProbeError(f"Non-string vintage value returned for {series_code}")
                    if raw_value == ".":
                        metrics["missing"] += 1
                        continue
                    key = (observation_date.isoformat(), vintage_date)
                    previous = values.get(key)
                    if previous is not None and previous != raw_value:
                        raise ProbeError(f"Conflicting duplicate vintage value for {series_code}")
                    values[key] = raw_value
            offset += len(observations)
            if offset >= expected:
                break

        metrics["values"] = len(values)
        return values, metrics


def main() -> int:
    api_key = os.environ.get("FRED_API_KEY")
    if not api_key:
        print("FRED_API_KEY is not configured.", file=sys.stderr)
        return 2

    timeout = httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=10.0)
    with httpx.Client(timeout=timeout) as client:
        probe = FredProbe(api_key, client)
        for series_code in SERIES:
            all_dates = probe.vintage_dates(series_code)
            historical_start = bisect_left(all_dates, HISTORICAL_WINDOW_START)
            historical_dates = all_dates[historical_start : historical_start + VINTAGE_WINDOW_SIZE]
            recent_dates = all_dates[-VINTAGE_WINDOW_SIZE:]
            if (
                len(historical_dates) < VINTAGE_WINDOW_SIZE
                or len(recent_dates) < VINTAGE_WINDOW_SIZE
            ):
                raise ProbeError(
                    f"Insufficient historical or recent vintage dates for {series_code}"
                )
            selected_dates = sorted(set(historical_dates + recent_dates))
            baseline: dict[tuple[str, str], str] | None = None
            print(
                f"{series_code}: comparing {len(selected_dates)} vintage dates "
                f"from the 2006 historical window and the recent window"
            )
            for batch_size in BATCH_SIZES:
                combined: dict[tuple[str, str], str] = {}
                total = {"requests": 0, "pages": 0, "raw_rows": 0, "values": 0, "missing": 0}
                for start in range(0, len(selected_dates), batch_size):
                    group = selected_dates[start : start + batch_size]
                    batch_values, metrics = probe.observation_map(series_code, group)
                    overlap = combined.keys() & batch_values.keys()
                    if any(combined[key] != batch_values[key] for key in overlap):
                        raise ProbeError(
                            f"Conflicting values across vintage batches for {series_code}"
                        )
                    combined.update(batch_values)
                    for key in total:
                        total[key] += metrics[key]
                if baseline is None:
                    baseline = combined
                elif combined != baseline:
                    missing = len(baseline.keys() - combined.keys())
                    extra = len(combined.keys() - baseline.keys())
                    changed = sum(
                        baseline[key] != combined[key] for key in baseline.keys() & combined.keys()
                    )
                    raise ProbeError(
                        f"{series_code} batch size {batch_size} changed results "
                        f"(missing={missing}, extra={extra}, changed={changed})"
                    )
                print(
                    f"  batch_size={batch_size}: requests={total['requests']}, "
                    f"pages={total['pages']}, raw_rows={total['raw_rows']}, "
                    f"values={total['values']}, missing_cells={total['missing']}"
                )
            print(f"{series_code}: all three batch sizes produced identical vintage/value maps")
    print("PASS: DGS5/DGS10 multi-vintage API probe completed without database access.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ProbeError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
