"""Record real FRED responses as test fixtures.

Usage (from apps/worker, with FRED_API_KEY set):
    python ../../scripts/dev/record_fred_fixtures.py PAYEMS DGS10

Writes apps/worker/tests/fixtures/fred/<code>_recorded.json. The API key is never written.
Large series are truncated to the most recent observations so the fixture stays small.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

BASE_URL = "https://api.stlouisfed.org/fred/series/observations"
OUTPUT_DIR = Path(__file__).resolve().parents[2] / "apps" / "worker" / "tests" / "fixtures" / "fred"
MAX_OBSERVATIONS = 60


def record(code: str, api_key: str) -> Path:
    """Fetch one series with all vintages and write a trimmed fixture."""
    params = {
        "series_id": code,
        "api_key": api_key,
        "file_type": "json",
        "realtime_start": "1776-07-04",
        "realtime_end": "9999-12-31",
        "sort_order": "desc",
        "limit": str(MAX_OBSERVATIONS),
    }
    response = httpx.get(BASE_URL, params=params, timeout=30.0)
    response.raise_for_status()
    body: dict[str, object] = response.json()
    observations = body["observations"]
    if not isinstance(observations, list):
        raise RuntimeError(f"{code}: unexpected response shape")
    body["observations"] = list(reversed(observations))
    body["count"] = len(observations)
    body["offset"] = 0
    body["sort_order"] = "asc"
    body["_note"] = (
        f"Recorded from api.stlouisfed.org on {datetime.now(UTC).date().isoformat()}, "
        f"latest {MAX_OBSERVATIONS} rows."
    )
    path = OUTPUT_DIR / f"{code.lower()}_recorded.json"
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    return path


def main(codes: list[str]) -> int:
    """Record each requested series."""
    api_key = os.environ.get("FRED_API_KEY")
    if not api_key:
        print("FRED_API_KEY is not set", file=sys.stderr)
        return 1
    if not codes:
        print("usage: record_fred_fixtures.py CODE [CODE ...]", file=sys.stderr)
        return 2
    for code in codes:
        print(record(code, api_key))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
