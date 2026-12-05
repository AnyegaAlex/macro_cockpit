from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from macro_engine.legacy_dashboard import BisProvider


class _Response:
    status_code = 200
    text = ""

    def __init__(self, payload: Any) -> None:
        self.payload = payload

    def json(self) -> Any:
        return self.payload


class _Cache:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {}
        self.writes: list[tuple[str, Any, int]] = []

    def get(self, key: str) -> Any | None:
        return self.values.get(key)

    def set(self, key: str, value: Any, ttl: int) -> None:
        self.values[key] = value
        self.writes.append((key, value, ttl))


class _Http:
    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, *, params: dict[str, Any], headers: dict[str, str]) -> _Response:
        self.calls.append({"url": url, "params": params, "headers": headers})
        return _Response(self.payload)


def _payload(
    country: str = "US",
    *,
    start: date = date(2020, 1, 1),
    periods: int = 2000,
    missing_indexes: set[int] | None = None,
) -> dict[str, Any]:
    missing_indexes = missing_indexes or set()
    dates = [start + timedelta(days=index) for index in range(periods)]
    values = [{"id": item.isoformat(), "name": item.isoformat()} for item in dates]
    observations: dict[str, list[Any]] = {}
    for index in range(periods):
        if index in missing_indexes:
            observations[str(index)] = ["0", 1, 0, None]
        else:
            observations[str(index)] = ["3.875", 0, 0, None]
    return {
        "data": {
            "structure": {
                "dimensions": {
                    "series": [
                        {"id": "FREQ", "keyPosition": 0, "values": [{"id": "D"}]},
                        {"id": "REF_AREA", "keyPosition": 1, "values": [{"id": country}]},
                    ],
                    "observation": [{"id": "TIME_PERIOD", "values": values}],
                },
                "attributes": {
                    "observation": [
                        {"id": "OBS_STATUS", "values": [{"id": "A"}, {"id": "M"}]},
                        {"id": "OBS_CONF", "values": [{"id": "F"}]},
                        {"id": "OBS_PRE_BREAK", "values": []},
                    ]
                },
            },
            "dataSets": [{"series": {"0:0": {"observations": observations}}}],
        }
    }


def _provider(payload: Any) -> tuple[BisProvider, _Http, _Cache]:
    http = _Http(payload)
    cache = _Cache()
    provider = BisProvider(
        http=http,  # type: ignore[arg-type]
        cache=cache,
        countries=("US",),
        cache_ttl={"D": 21_600},
    )
    return provider, http, cache


def test_requests_2000_observations_and_caches_only_validated_business_days() -> None:
    provider, http, cache = _provider(_payload())

    series = provider._fetch_one("US", "test-run")

    assert len(series.values) >= 1260
    assert all(item.date.weekday() < 5 for item in series.values)
    assert http.calls[0]["params"] == {"lastNObservations": 2000}
    assert http.calls[0]["url"].endswith(".US")
    assert cache.writes[0][0] == "bis:cbpol:v3:US"


def test_documented_missing_status_is_skipped_not_counted_as_a_value() -> None:
    payload = _payload(periods=2000, missing_indexes={0, 1, 2})
    rows = BisProvider._normalise_sdmx_response(payload, "US")

    assert len(rows) >= 1260
    assert all(row["date"] != "2020-01-01" for row in rows)


def test_rejects_malformed_observation_instead_of_silently_skipping_it() -> None:
    payload = _payload()
    payload["data"]["dataSets"][0]["series"]["0:0"]["observations"]["0"] = ["bad"]

    with pytest.raises(RuntimeError, match="malformed attributes"):
        BisProvider._normalise_sdmx_response(payload, "US")


def test_rejects_non_finite_normal_observation() -> None:
    payload = _payload()
    payload["data"]["dataSets"][0]["series"]["0:0"]["observations"]["0"][0] = "NaN"

    with pytest.raises(RuntimeError, match="non-finite"):
        BisProvider._normalise_sdmx_response(payload, "US")


def test_rejects_incomplete_observation_index_map() -> None:
    payload = _payload()
    del payload["data"]["dataSets"][0]["series"]["0:0"]["observations"]["5"]

    with pytest.raises(RuntimeError, match="indexes do not reconcile"):
        BisProvider._normalise_sdmx_response(payload, "US")


def test_rejects_duplicate_dates_and_wrong_country() -> None:
    payload = _payload()
    dates = payload["data"]["structure"]["dimensions"]["observation"][0]["values"]
    dates[1]["id"] = dates[0]["id"]
    with pytest.raises(RuntimeError, match="duplicate observation date"):
        BisProvider._normalise_sdmx_response(payload, "US")

    with pytest.raises(RuntimeError, match="does not match requested"):
        BisProvider._normalise_sdmx_response(_payload(country="GB"), "US")


def test_rejects_insufficient_valid_business_day_history() -> None:
    with pytest.raises(RuntimeError, match="at least 1260 required"):
        BisProvider._normalise_sdmx_response(_payload(periods=1500), "US")


def test_one_market_failure_discards_other_market_results() -> None:
    good = _payload()
    http = _Http(good)
    provider = BisProvider(
        http=http,  # type: ignore[arg-type]
        cache=_Cache(),
        countries=("US", "GB"),
        cache_ttl={"D": 21_600},
    )
    result = provider.fetch("test-run")

    assert result.series == {}
    assert len(result.errors) == 1


def test_invalid_response_is_not_cached() -> None:
    payload = _payload()
    del payload["data"]["dataSets"][0]["series"]["0:0"]["observations"]["5"]
    provider, _http, cache = _provider(payload)

    with pytest.raises(RuntimeError, match="indexes do not reconcile"):
        provider._fetch_one("US", "test-run")
    assert cache.writes == []


def test_rejects_non_daily_time_periods() -> None:
    payload = _payload()
    payload["data"]["structure"]["dimensions"]["observation"][0]["values"][0]["id"] = "2020-01"

    with pytest.raises(RuntimeError, match="invalid daily period"):
        BisProvider._normalise_sdmx_response(payload, "US")
