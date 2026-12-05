from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from macro_engine.legacy_dashboard import YahooProvider, YahooSpec


class _Response:
    status_code = 200
    text = ""

    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def json(self) -> Any:
        return self._payload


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


def _chart(
    timestamps: list[int],
    closes: list[float | None],
    *,
    timezone_name: str = "America/New_York",
    adjusted: list[float | None] | None = None,
) -> dict[str, Any]:
    indicators: dict[str, Any] = {"quote": [{"close": closes}]}
    if adjusted is not None:
        indicators["adjclose"] = [{"adjclose": adjusted}]
    return {
        "meta": {"exchangeTimezoneName": timezone_name},
        "timestamp": timestamps,
        "indicators": indicators,
    }


def _provider(payload: Any) -> tuple[YahooProvider, _Http, _Cache]:
    http = _Http(payload)
    cache = _Cache()
    provider = YahooProvider(
        http=http,  # type: ignore[arg-type]
        cache=cache,
        specs=(YahooSpec("^TEST", "Test index", "idx"),),
        cache_ttl={"D": 21_600},
    )
    return provider, http, cache


def _epoch(value: str) -> int:
    return int(datetime.fromisoformat(value).timestamp())


def test_uses_exchange_local_date_and_latest_timestamp_for_duplicate_session() -> None:
    result = _chart(
        [
            _epoch("2021-12-05T23:00:00+00:00"),
            _epoch("2021-12-06T06:37:45+00:00"),
            _epoch("2021-12-06T23:00:00+00:00"),
        ],
        [100.0, 101.0, 102.0],
        timezone_name="Australia/Sydney",
        adjusted=[100.0, 101.0, 102.0],
    )

    rows = YahooProvider._normalise_chart_result(result, "^AXJO")

    assert rows == [
        {"date": "2021-12-06", "value": 101.0},
        {"date": "2021-12-07", "value": 102.0},
    ]


def test_exchange_local_date_respects_daylight_saving_transition() -> None:
    result = _chart(
        [
            _epoch("2026-03-08T04:30:00+00:00"),
            _epoch("2026-03-08T07:30:00+00:00"),
        ],
        [10.0, 11.0],
    )

    rows = YahooProvider._normalise_chart_result(result, "^TEST")

    assert [row["date"] for row in rows] == ["2026-03-07", "2026-03-08"]


def test_prefers_adjusted_close_when_available() -> None:
    result = _chart(
        [_epoch("2026-01-05T21:00:00+00:00")],
        [12.5],
        adjusted=[11.5],
    )

    assert YahooProvider._normalise_chart_result(result, "^TEST") == [
        {"date": "2026-01-05", "value": 11.5}
    ]


def test_falls_back_to_close_when_adjusted_close_is_null() -> None:
    result = _chart(
        [_epoch("2026-01-05T21:00:00+00:00")],
        [12.5],
        adjusted=[None],
    )

    assert YahooProvider._normalise_chart_result(result, "^TEST") == [
        {"date": "2026-01-05", "value": 12.5}
    ]


@pytest.mark.parametrize(
    ("result", "message"),
    [
        ({"timestamp": [1], "indicators": {}}, "exchangeTimezoneName"),
        (
            {
                "meta": {"exchangeTimezoneName": "Not/A_Timezone"},
                "timestamp": [1],
                "indicators": {"quote": [{"close": [1.0]}]},
            },
            "invalid exchange timezone",
        ),
        (
            {
                "meta": {"exchangeTimezoneName": "UTC"},
                "timestamp": [1, 2],
                "indicators": {"quote": [{"close": [1.0]}]},
            },
            "close array does not match",
        ),
    ],
)
def test_rejects_missing_timezone_or_malformed_price_arrays(
    result: dict[str, Any], message: str
) -> None:
    with pytest.raises(RuntimeError, match=message):
        YahooProvider._normalise_chart_result(result, "^TEST")


def test_rejects_non_positive_or_non_finite_prices() -> None:
    result = _chart([_epoch("2026-01-05T21:00:00+00:00")], [0.0])

    with pytest.raises(RuntimeError, match="finite and positive"):
        YahooProvider._normalise_chart_result(result, "^TEST")


def test_fetch_requests_ten_years_and_uses_versioned_exchange_date_cache() -> None:
    start = date(2020, 1, 1)
    timestamps = [
        int(datetime.combine(start + timedelta(days=index), datetime.min.time(), UTC).timestamp())
        for index in range(1260)
    ]
    result = _chart(timestamps, [100.0 + index for index in range(len(timestamps))])
    provider, http, cache = _provider({"chart": {"result": [result], "error": None}})

    series = provider._fetch_one(provider.specs[0], "test-run")

    assert series is not None
    assert len(series.values) == 1260
    assert http.calls[0]["params"] == {"range": "10y", "interval": "1d"}
    assert cache.writes[0][0] == "yahoo:v2:10y:1d:^TEST"
    assert cache.writes[0][2] == 21_600


def test_fetch_rejects_history_shorter_than_five_years_of_daily_observations() -> None:
    timestamps = [
        int(datetime(2025, 1, 1, tzinfo=UTC).timestamp()) + index * 86_400 for index in range(1259)
    ]
    result = _chart(timestamps, [100.0] * len(timestamps))
    provider, _http, cache = _provider({"chart": {"result": [result], "error": None}})

    with pytest.raises(RuntimeError, match="at least 1260 required"):
        provider._fetch_one(provider.specs[0], "test-run")
    assert cache.writes == []
