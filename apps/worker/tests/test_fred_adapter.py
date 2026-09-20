from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal

import httpx
import pytest

from app.core.errors import DataValidationError, SourceError
from app.sources.fred import FredSource
from tests.conftest import load_fixture

API_KEY = "secret-key-123"
Factory = Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient]
TODAY = date(2026, 9, 20)


def _source(client: httpx.AsyncClient, **kwargs: object) -> FredSource:
    return FredSource(api_key=API_KEY, client=client, retry_wait_seconds=0.0, **kwargs)  # type: ignore[arg-type]


async def test_fetch_requests_the_full_real_time_range(make_client: Factory) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=load_fixture("payems_vintages.json"))

    source = _source(make_client(handler))
    pages = await source.fetch("PAYEMS")

    assert len(pages) == 1
    params = seen[0].url.params
    assert params["series_id"] == "PAYEMS"
    assert params["realtime_start"] == "1776-07-04"
    assert params["realtime_end"] == "9999-12-31"
    assert params["file_type"] == "json"


async def test_parse_keeps_every_vintage(make_client: Factory) -> None:
    source = _source(make_client(lambda r: httpx.Response(200, json={})))
    parsed = source.parse("PAYEMS", [load_fixture("payems_vintages.json")])
    source.validate("PAYEMS", parsed, TODAY)

    assert parsed.rows_fetched == 6
    assert parsed.rows_skipped_missing == 0
    first = parsed.rows[0]
    assert (first.obs_date, first.vintage_date, first.value) == (
        date(2024, 1, 1),
        date(2024, 2, 2),
        Decimal("157000"),
    )
    jan = [r for r in parsed.rows if r.obs_date == date(2024, 1, 1)]
    assert [r.value for r in jan] == [Decimal("157000"), Decimal("157100"), Decimal("157050")]


async def test_missing_values_are_skipped_and_counted(make_client: Factory) -> None:
    source = _source(make_client(lambda r: httpx.Response(200, json={})))
    parsed = source.parse("DGS10", [load_fixture("dgs10_with_missing.json")])

    assert parsed.rows_fetched == 3
    assert parsed.rows_skipped_missing == 1
    assert [r.value for r in parsed.rows] == [Decimal("3.95"), Decimal("3.91")]


async def test_fetch_follows_pagination(make_client: Factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        name = "dgs10_page1.json" if offset == 0 else "dgs10_page2.json"
        return httpx.Response(200, json=load_fixture(name))

    source = _source(make_client(handler), page_limit=2)
    pages = await source.fetch("DGS10")
    parsed = source.parse("DGS10", pages)

    assert len(pages) == 2
    assert [r.value for r in parsed.rows] == [Decimal("3.95"), Decimal("3.91"), Decimal("3.99")]


async def test_fetch_fails_when_pages_run_short(make_client: Factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = load_fixture("dgs10_page1.json")
        body["count"] = 5
        body["observations"] = [] if int(request.url.params["offset"]) else body["observations"]
        return httpx.Response(200, json=body)

    source = _source(make_client(handler), page_limit=2)
    with pytest.raises(SourceError, match="empty page"):
        await source.fetch("DGS10")


async def test_retries_transient_errors_then_succeeds(make_client: Factory) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 2:
            return httpx.Response(429 if calls["n"] == 1 else 503)
        return httpx.Response(200, json=load_fixture("dgs10_with_missing.json"))

    source = _source(make_client(handler))
    pages = await source.fetch("DGS10")
    assert calls["n"] == 3
    assert len(pages) == 1


async def test_gives_up_after_max_attempts_without_leaking_the_key(make_client: Factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connect failed", request=request)

    source = _source(make_client(handler), max_attempts=2)
    with pytest.raises(SourceError) as excinfo:
        await source.fetch("DGS10")
    assert API_KEY not in str(excinfo.value)
    assert API_KEY not in repr(excinfo.value.__cause__)


async def test_client_error_is_not_retried_and_reports_message(make_client: Factory) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400, json=load_fixture("error_bad_series.json"))

    source = _source(make_client(handler))
    with pytest.raises(SourceError, match="series does not exist") as excinfo:
        await source.fetch("NOPE")
    assert calls["n"] == 1
    assert API_KEY not in str(excinfo.value)


async def test_invalid_json_is_a_source_error(make_client: Factory) -> None:
    source = _source(make_client(lambda r: httpx.Response(200, content=b"<html>")))
    with pytest.raises(SourceError, match="invalid JSON"):
        await source.fetch("DGS10")


@pytest.mark.parametrize(
    "observation",
    [
        {"date": "2024-01-01", "realtime_start": "2024-01-02", "value": "abc"},
        {"date": "2024-01-01", "realtime_start": "2024-01-02", "value": "NaN"},
        {"date": "2024-01-01", "realtime_start": "2024-01-02", "value": 3.5},
        {"date": "not-a-date", "realtime_start": "2024-01-02", "value": "1"},
        {"date": "2024-01-01", "value": "1"},
    ],
)
async def test_malformed_observations_are_rejected(
    make_client: Factory, observation: dict[str, object]
) -> None:
    source = _source(make_client(lambda r: httpx.Response(200, json={})))
    with pytest.raises(DataValidationError):
        source.parse("DGS10", [{"observations": [observation]}])


async def test_to_observations_drops_exact_duplicates(make_client: Factory) -> None:
    source = _source(make_client(lambda r: httpx.Response(200, json={})))
    page = load_fixture("dgs10_page1.json")
    parsed = source.parse("DGS10", [page, page])
    observations = source.to_observations("fred.DGS10", parsed)
    assert len(parsed.rows) == 4
    assert len(observations) == 2
    assert {o.series_id for o in observations} == {"fred.DGS10"}


def test_empty_api_key_is_rejected() -> None:
    with pytest.raises(ValueError, match="api_key"):
        FredSource(api_key="", client=httpx.AsyncClient())
