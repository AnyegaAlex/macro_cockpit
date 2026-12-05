from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, cast

import httpx
import pytest

from app.core.errors import DataValidationError, SourceError
from app.sources.fred import MAX_VINTAGE_DATES_PER_REQUEST, FredSource
from tests.conftest import load_fixture

API_KEY = "secret-key-123"
Factory = Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient]
TODAY = date(2026, 9, 20)
VINTAGES = ["2024-02-02", "2024-03-08", "2024-04-05"]


def _source(client: httpx.AsyncClient, **kwargs: object) -> FredSource:
    return FredSource(
        api_key=API_KEY,
        client=client,
        retry_wait_seconds=0.0,
        min_request_interval_seconds=0.0,
        **kwargs,  # type: ignore[arg-type]
    )


def _vintages_response(values: list[str] | None = None) -> dict[str, object]:
    dates = VINTAGES if values is None else values
    return {"count": len(dates), "offset": 0, "limit": 10_000, "vintage_dates": dates}


def _matrix_response(
    rows: list[dict[str, str]], *, count: int | None = None, offset: int = 0
) -> dict[str, object]:
    return {
        "count": len(rows) if count is None else count,
        "offset": offset,
        "observations": rows,
    }


async def test_fetch_requests_actual_vintages_and_output_type_three(
    make_client: Factory,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response())
        return httpx.Response(
            200,
            json=_matrix_response(
                [
                    {
                        "date": "2024-01-01",
                        "PAYEMS_20240202": "157000",
                        "PAYEMS_20240308": "157100",
                        "PAYEMS_20240405": "157050",
                    }
                ],
            ),
        )

    source = _source(make_client(handler))
    pages = await source.fetch("PAYEMS")
    parsed = source.parse("PAYEMS", pages)

    assert len(pages) == 1
    vintage_request, observation_request = seen
    assert vintage_request.url.path.endswith("/series/vintagedates")
    assert vintage_request.url.params["series_id"] == "PAYEMS"
    assert vintage_request.url.params["limit"] == "10000"
    params = observation_request.url.params
    assert observation_request.url.path.endswith("/series/observations")
    assert params["series_id"] == "PAYEMS"
    assert params["file_type"] == "json"
    assert params["output_type"] == "3"
    assert params["vintage_dates"] == ",".join(VINTAGES)
    assert "realtime_start" not in params
    assert "realtime_end" not in params
    assert [row.vintage_date for row in parsed.rows] == [
        date(2024, 2, 2),
        date(2024, 3, 8),
        date(2024, 4, 5),
    ]
    assert [row.value for row in parsed.rows] == [
        Decimal("157000"),
        Decimal("157100"),
        Decimal("157050"),
    ]


@pytest.mark.parametrize("series_code", ["DFF", "DGS5", "DGS10"])
async def test_problem_daily_series_keep_small_pages_and_only_dff_is_single_vintage(
    make_client: Factory, series_code: str
) -> None:
    requested: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response())
        requested.append(request)
        vintage_dates = request.url.params["vintage_dates"].split(",")
        row = {
            "date": "2024-01-01",
            **{
                f"{series_code}_{value.replace('-', '')}": str(1.25 + VINTAGES.index(value))
                for value in vintage_dates
            },
        }
        return httpx.Response(200, json=_matrix_response([row]))

    source = _source(make_client(handler))
    pages = await source.fetch(series_code)

    expected_batches = VINTAGES if series_code == "DFF" else [",".join(VINTAGES)]
    assert len(pages) == len(expected_batches)
    assert [request.url.params["vintage_dates"] for request in requested] == expected_batches
    assert all(request.url.params["limit"] == "1000" for request in requested)
    assert all(request.url.params["offset"] == "0" for request in requested)

    parsed = source.parse(series_code, pages)
    assert [row.vintage_date.isoformat() for row in parsed.rows] == VINTAGES
    assert [row.value for row in parsed.rows] == [Decimal("1.25"), Decimal("2.25"), Decimal("3.25")]


async def test_dff_first_vintage_is_partitioned_by_observation_year_only(
    make_client: Factory,
) -> None:
    requests: list[httpx.Request] = []
    later_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2005-06-28", "2005-07-06"]))
        vintage = request.url.params["vintage_dates"]
        if vintage == "2005-07-06":
            later_requests.append(request)
            assert "observation_start" not in request.url.params
            assert "observation_end" not in request.url.params
            return httpx.Response(
                200,
                json=_matrix_response([{"date": "1954-07-01", "DFF_20050706": "1.5"}], count=1),
            )
        requests.append(request)
        start = request.url.params["observation_start"]
        assert request.url.params["observation_end"]
        assert vintage == "2005-06-28"
        assert request.url.params["output_type"] == "3"
        assert request.url.params["limit"] == "1000"
        assert request.url.params["offset"] == "0"
        return httpx.Response(
            200,
            json=_matrix_response([{"date": start, "DFF_20050628": "1.25"}], count=1),
        )

    source = _source(make_client(handler))
    batches = [batch async for batch in source.iter_batches("DFF")]

    assert len(batches) == 2
    assert batches[0].batch_key == "fred-vintages:2005-06-28:2005-06-28"
    assert batches[0].cursor_after == {"last_vintage_date": "2005-06-28"}
    payload = await batches[0].fetch()
    parsed = source.parse("DFF", payload)
    source.validate("DFF", parsed, TODAY)

    assert len(requests) == 52
    assert requests[0].url.params["observation_start"] == "1954-07-01"
    assert requests[0].url.params["observation_end"] == "1954-12-31"
    assert requests[-1].url.params["observation_start"] == "2005-01-01"
    assert requests[-1].url.params["observation_end"] == "2005-06-28"
    assert all(request.url.params["series_id"] == "DFF" for request in requests)
    assert len(parsed.rows) == 52
    assert {row.vintage_date for row in parsed.rows} == {date(2005, 6, 28)}

    # The next DFF vintage keeps the original unpartitioned single-vintage path.
    later_payload = await batches[1].fetch()
    assert len(later_requests) == 1
    assert later_payload[0]["observations"] == [
        {"date": "1954-07-01", "realtime_start": "2005-07-06", "value": "1.5"}
    ]


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_valid_zero_observation_vintage_is_accepted(
    make_client: Factory, series_code: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2006-02-03"]))
        return httpx.Response(
            200,
            json={
                "realtime_start": "2006-02-03",
                "realtime_end": "2006-02-03",
                "observation_start": "1776-07-04",
                "observation_end": "9999-12-31",
                "units": "lin",
                "output_type": 3,
                "file_type": "json",
                "order_by": "observation_date",
                "sort_order": "asc",
                "count": 0,
                "offset": 0,
                "limit": 1000,
                "observations": [],
            },
        )

    source = _source(make_client(handler))
    batches = [batch async for batch in source.iter_batches(series_code)]
    payload = await batches[0].fetch()
    parsed = source.parse(series_code, payload)
    source.validate(series_code, parsed, TODAY)

    assert batches[0].batch_key == "fred-vintages:2006-02-03:2006-02-03"
    assert payload == [
        {
            "observations": [],
            "_fred_count": 0,
            "_fred_empty_response": True,
            "_fred_sentinel_empty": False,
        }
    ]
    assert parsed.rows == ()
    assert parsed.rows_fetched == 0
    assert parsed.valid_empty_response is True


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_unrequested_vintage_column_without_requested_column_is_rejected(
    make_client: Factory, series_code: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2006-02-03"]))
        return httpx.Response(
            200,
            json=_matrix_response([{"date": "2006-02-02", f"{series_code}_20060131": "4.5"}]),
        )

    source = _source(make_client(handler))
    with pytest.raises(SourceError, match="invalid vintage column"):
        await source.fetch(series_code)


@pytest.mark.parametrize(("series_code", "revised_value"), [("DGS5", "10.09"), ("DGS10", "10.36")])
async def test_production_sparse_vintage_pagination_stops_at_empty_filtered_page(
    make_client: Factory, series_code: str, revised_value: str
) -> None:
    """Reproduce FRED's 11,504 count but only 6,026 output_type=3 rows."""
    requested_offsets: list[int] = []
    reported_count = 11_504
    returned_rows = 6_026
    page_limit = 1_000

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2006-02-07"]))

        offset = int(request.url.params["offset"])
        requested_offsets.append(offset)
        page_size = min(page_limit, max(0, returned_rows - offset))
        observations: list[dict[str, str]] = []
        for index in range(offset, offset + page_size):
            if index == 0:
                observations.append(
                    {"date": "1982-12-31", f"{series_code}_20060207": revised_value}
                )
            else:
                observations.append(
                    {"date": (date(1983, 1, 3) + timedelta(days=index - 1)).isoformat()}
                )

        return httpx.Response(
            200,
            json={
                "realtime_start": "2006-02-07",
                "realtime_end": "2006-02-07",
                "observation_start": "1600-01-01",
                "observation_end": "9999-12-31",
                "units": "lin",
                "output_type": 3,
                "file_type": "json",
                "order_by": "observation_date",
                "sort_order": "asc",
                "count": reported_count,
                "offset": offset,
                "limit": page_limit,
                "observations": observations,
            },
        )

    source = _source(make_client(handler))
    batches = [batch async for batch in source.iter_batches(series_code)]
    payload = await batches[0].fetch()
    parsed = source.parse(series_code, payload)
    source.validate(series_code, parsed, TODAY)

    assert requested_offsets == [0, 1000, 2000, 3000, 4000, 5000, 6000, 6026]
    assert len(payload) == 7
    assert sum(len(page["observations"]) for page in payload) == 1
    assert payload[0]["observations"] == [
        {
            "date": "1982-12-31",
            "realtime_start": "2006-02-07",
            "value": revised_value,
        }
    ]
    assert all(not page["observations"] for page in payload[1:])
    assert len(parsed.rows) == 1
    assert parsed.rows[0].obs_date == date(1982, 12, 31)
    assert parsed.rows[0].vintage_date == date(2006, 2, 7)
    assert parsed.rows[0].value == Decimal(revised_value)
    assert parsed.rows_fetched == 1
    assert parsed.rows_skipped_missing == 0


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_sparse_vintage_empty_first_page_is_not_treated_as_end_of_results(
    make_client: Factory, series_code: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2006-02-07"]))
        return httpx.Response(
            200,
            json={"count": 11_504, "offset": 0, "limit": 1000, "observations": []},
        )

    source = _source(make_client(handler))
    with pytest.raises(SourceError, match="empty page"):
        await source.fetch(series_code)


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_vintage_with_only_unchanged_rows_is_not_valid_empty_batch(
    make_client: Factory, series_code: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2006-02-07"]))
        return httpx.Response(
            200,
            json=_matrix_response(
                [{"date": "1983-01-03"}, {"date": "1983-01-04"}],
            ),
        )

    source = _source(make_client(handler))
    batches = [batch async for batch in source.iter_batches(series_code)]
    parsed = source.parse(series_code, await batches[0].fetch())

    assert parsed.rows == ()
    assert parsed.rows_fetched == 0
    assert parsed.valid_empty_response is False
    with pytest.raises(DataValidationError, match="no usable observations"):
        source.validate(series_code, parsed, TODAY)


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_production_placeholder_sentinel_is_accepted_as_empty_vintage(
    make_client: Factory, series_code: str
) -> None:
    """Match the exact HTTP 200 response observed in the failed production run."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2006-02-03"]))
        return httpx.Response(
            200,
            json={
                "count": 1,
                "offset": 0,
                "limit": 1000,
                "observations": [
                    {
                        "date": "1982-12-31",
                        f"{series_code}_20060203": ".",
                    }
                ],
            },
        )

    source = _source(make_client(handler))
    batches = [batch async for batch in source.iter_batches(series_code)]
    payload = await batches[0].fetch()
    parsed = source.parse(series_code, payload)
    source.validate(series_code, parsed, TODAY)

    assert payload == [
        {
            "observations": [],
            "_fred_count": 1,
            "_fred_empty_response": True,
            "_fred_sentinel_empty": True,
        }
    ]
    assert parsed.rows == ()
    assert parsed.rows_fetched == 0
    assert parsed.rows_skipped_missing == 0
    assert parsed.valid_empty_response is True


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_next_vintage_failure_logs_full_matrix_diagnostics(
    make_client: Factory, series_code: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Keep the known sentinel batch separate from a malformed following vintage."""
    second_row = {"date": "1982-12-31", f"{series_code}_20060203": "."}
    second_response = {
        "count": 1,
        "offset": 0,
        "limit": 1000,
        "observations": [second_row],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2006-02-03", "2006-02-06"]))
        vintage = request.url.params["vintage_dates"]
        if vintage == "2006-02-03":
            return httpx.Response(
                200,
                json={
                    "count": 1,
                    "offset": 0,
                    "limit": 1000,
                    "observations": [{"date": "1982-12-31", f"{series_code}_20060203": "."}],
                },
            )
        return httpx.Response(200, json=second_response)

    source = _source(make_client(handler), vintage_batch_size=1)
    batches = [batch async for batch in source.iter_batches(series_code)]
    assert len(batches) == 2
    assert await batches[0].fetch() == [
        {
            "observations": [],
            "_fred_count": 1,
            "_fred_empty_response": True,
            "_fred_sentinel_empty": True,
        }
    ]

    with caplog.at_level(logging.ERROR, logger="app.sources.fred"):
        with pytest.raises(SourceError, match="invalid vintage column"):
            await batches[1].fetch()

    diagnostic = cast(
        Any,
        next(
            record
            for record in caplog.records
            if record.message == "FRED vintage matrix normalization failed"
        ),
    )
    assert diagnostic.series_id == series_code
    assert diagnostic.vintage_dates == ["2006-02-06"]
    assert diagnostic.request_offset == 0
    assert diagnostic.request_limit == 1000
    assert diagnostic.response_count == 1
    assert diagnostic.requested_vintage_columns == [f"{series_code}_20060206"]
    assert diagnostic.observed_vintage_columns == [f"{series_code}_20060203"]
    assert diagnostic.offending_rows == [
        {
            "row_index": 0,
            "reasons": ["unexpected vintage column"],
            "row": second_row,
        }
    ]
    assert diagnostic.response_body == second_response


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_placeholder_on_an_ordinary_observation_date_is_not_empty_batch(
    make_client: Factory, series_code: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2006-02-03"]))
        return httpx.Response(
            200,
            json=_matrix_response([{"date": "2006-02-02", f"{series_code}_20060203": "."}]),
        )

    source = _source(make_client(handler))
    batches = [batch async for batch in source.iter_batches(series_code)]
    parsed = source.parse(series_code, await batches[0].fetch())

    assert parsed.rows == ()
    assert parsed.rows_fetched == 1
    assert parsed.rows_skipped_missing == 1
    assert parsed.valid_empty_response is False
    with pytest.raises(DataValidationError, match="no usable observations"):
        source.validate(series_code, parsed, TODAY)


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_placeholder_mixed_with_usable_observation_is_not_empty_batch(
    make_client: Factory, series_code: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2006-02-03"]))
        return httpx.Response(
            200,
            json=_matrix_response(
                [
                    {"date": "1982-12-31", f"{series_code}_20060203": "."},
                    {"date": "2024-01-01", f"{series_code}_20060203": "4.5"},
                ]
            ),
        )

    source = _source(make_client(handler))
    batches = [batch async for batch in source.iter_batches(series_code)]
    parsed = source.parse(series_code, await batches[0].fetch())
    source.validate(series_code, parsed, TODAY)

    assert len(parsed.rows) == 1
    assert parsed.rows[0].value == Decimal("4.5")
    assert parsed.rows_fetched == 2
    assert parsed.rows_skipped_missing == 1
    assert parsed.valid_empty_response is False


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_unexpected_vintage_column_near_sentinel_shape_is_rejected(
    make_client: Factory, series_code: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2006-02-03"]))
        return httpx.Response(
            200,
            json=_matrix_response([{"date": "1982-12-31", f"{series_code}_20060131": "."}]),
        )

    source = _source(make_client(handler))
    with pytest.raises(SourceError, match="invalid vintage column"):
        await source.fetch(series_code)


async def test_zero_count_with_observation_rows_is_rejected(make_client: Factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(["2006-02-03"]))
        return httpx.Response(
            200,
            json=_matrix_response([{"date": "2006-02-02", "DGS5_20060203": "4.5"}], count=0),
        )

    source = _source(make_client(handler))
    with pytest.raises(SourceError, match="observations with count zero"):
        await source.fetch("DGS5")


@pytest.mark.parametrize("series_code", ["DFF", "DGS5", "DGS10"])
async def test_problem_daily_series_follow_observation_pagination(
    make_client: Factory, series_code: str
) -> None:
    requested: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response([VINTAGES[0]]))
        requested.append(request)
        offset = int(request.url.params["offset"])
        rows = (
            [
                {"date": "2024-01-01", f"{series_code}_20240202": "1.0"},
                {"date": "2024-01-02", f"{series_code}_20240202": "1.1"},
            ]
            if offset == 0
            else [{"date": "2024-01-03", f"{series_code}_20240202": "1.2"}]
        )
        return httpx.Response(200, json=_matrix_response(rows, count=3, offset=offset))

    source = _source(make_client(handler), page_limit=2)
    pages = await source.fetch(series_code)

    assert len(pages) == 2
    assert [request.url.params["limit"] for request in requested] == ["2", "2"]
    assert [request.url.params["offset"] for request in requested] == ["0", "2"]


async def test_fetch_splits_large_vintage_lists_into_bounded_batches(
    make_client: Factory,
) -> None:
    first = date(2000, 1, 1)
    vintage_dates = [(first + timedelta(days=i)).isoformat() for i in range(2001)]
    observation_batches: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(vintage_dates))
        batch = request.url.params["vintage_dates"].split(",")
        observation_batches.append(batch)
        return httpx.Response(200, json=_matrix_response([]))

    source = _source(make_client(handler))
    pages = await source.fetch("PAYEMS")

    assert len(pages) == 101
    assert len(observation_batches) == 101
    assert [len(batch) for batch in observation_batches] == [20] * 100 + [1]
    assert all(len(batch) <= MAX_VINTAGE_DATES_PER_REQUEST for batch in observation_batches)
    assert [value for batch in observation_batches for value in batch] == vintage_dates


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
@pytest.mark.parametrize("batch_size", [5, 10, 20])
async def test_dgs_vintage_batch_sizes_bound_requests_without_dropping_dates(
    make_client: Factory, series_code: str, batch_size: int
) -> None:
    first = date(2000, 1, 1)
    vintage_dates = [(first + timedelta(days=i)).isoformat() for i in range(43)]
    requested_batches: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(vintage_dates))
        batch = request.url.params["vintage_dates"].split(",")
        requested_batches.append(batch)
        row = {
            "date": "2024-01-01",
            **{
                f"{series_code}_{value.replace('-', '')}": str(vintage_dates.index(value) + 1)
                for value in batch
            },
        }
        return httpx.Response(
            200,
            json=_matrix_response([row], offset=int(request.url.params["offset"])),
        )

    source = _source(make_client(handler), vintage_batch_size=batch_size)
    batches = [batch async for batch in source.iter_batches(series_code)]
    payload = []
    for batch in batches:
        payload.extend(await batch.fetch())
    parsed = source.parse(series_code, payload)
    source.validate(series_code, parsed, TODAY)

    expected_sizes = [batch_size] * (len(vintage_dates) // batch_size)
    if len(vintage_dates) % batch_size:
        expected_sizes.append(len(vintage_dates) % batch_size)
    assert [len(batch) for batch in requested_batches] == expected_sizes
    assert [value for batch in requested_batches for value in batch] == vintage_dates
    assert [batch.cursor_after["last_vintage_date"] for batch in batches] == [
        batch[-1] for batch in requested_batches
    ]
    assert [row.vintage_date.isoformat() for row in parsed.rows] == vintage_dates
    assert [row.value for row in parsed.rows] == [
        Decimal(index + 1) for index in range(len(vintage_dates))
    ]
    assert len(requested_batches) < len(vintage_dates)


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_multi_vintage_sparse_pagination_preserves_each_vintage(
    make_client: Factory, series_code: str
) -> None:
    vintage_dates = ["2006-02-07", "2006-02-08"]
    requested_offsets: list[int] = []
    reported_count = 11_504
    returned_rows = 1_001

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(vintage_dates))
        offset = int(request.url.params["offset"])
        requested_offsets.append(offset)
        page_size = min(1_000, max(0, returned_rows - offset))
        observations: list[dict[str, str]] = []
        for index in range(offset, offset + page_size):
            row = {"date": (date(1983, 1, 1) + timedelta(days=index)).isoformat()}
            if index == 0:
                row[f"{series_code}_20060207"] = "4.5"
            if index == 1_000:
                row[f"{series_code}_20060208"] = "4.6"
            observations.append(row)
        return httpx.Response(
            200,
            json={
                "count": reported_count,
                "offset": offset,
                "limit": 1_000,
                "observations": observations,
            },
        )

    source = _source(make_client(handler), vintage_batch_size=2)
    payload = await source.fetch(series_code)
    parsed = source.parse(series_code, payload)

    assert requested_offsets == [0, 1_000, 1_001]
    assert len(payload) == 2
    assert [(row.obs_date, row.vintage_date, row.value) for row in parsed.rows] == [
        (date(1983, 1, 1), date(2006, 2, 7), Decimal("4.5")),
        (date(1985, 9, 27), date(2006, 2, 8), Decimal("4.6")),
    ]


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_known_placeholder_sentinel_is_accepted_inside_multi_vintage_batch(
    make_client: Factory, series_code: str
) -> None:
    vintage_dates = ["2006-02-03", "2006-02-06"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response(vintage_dates))
        return httpx.Response(
            200,
            json={
                "count": 1,
                "offset": 0,
                "limit": 1_000,
                "observations": [{"date": "1982-12-31", f"{series_code}_20060203": "."}],
            },
        )

    source = _source(make_client(handler), vintage_batch_size=2)
    batches = [batch async for batch in source.iter_batches(series_code)]
    payload = await batches[0].fetch()
    parsed = source.parse(series_code, payload)
    source.validate(series_code, parsed, TODAY)

    assert parsed.rows == ()
    assert parsed.valid_empty_response is True
    assert payload[0]["_fred_sentinel_empty"] is True


async def test_parse_keeps_every_original_vintage(make_client: Factory) -> None:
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
    assert [r.vintage_date for r in jan] == [
        date(2024, 2, 2),
        date(2024, 3, 8),
        date(2024, 4, 5),
    ]


async def test_missing_values_are_skipped_and_counted(make_client: Factory) -> None:
    source = _source(make_client(lambda r: httpx.Response(200, json={})))
    parsed = source.parse("DGS10", [load_fixture("dgs10_with_missing.json")])

    assert parsed.rows_fetched == 3
    assert parsed.rows_skipped_missing == 1
    assert [r.value for r in parsed.rows] == [Decimal("3.95"), Decimal("3.91")]


async def test_fetch_follows_observation_pagination(make_client: Factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response())
        offset = int(request.url.params["offset"])
        if offset == 0:
            rows = [
                {"date": "2024-01-01", "PAYEMS_20240202": "157000"},
                {"date": "2024-01-02", "PAYEMS_20240202": "157100"},
            ]
        else:
            rows = [{"date": "2024-01-03", "PAYEMS_20240308": "157050"}]
        return httpx.Response(200, json=_matrix_response(rows, count=3, offset=offset))

    source = _source(make_client(handler), page_limit=2)
    pages = await source.fetch("PAYEMS")
    parsed = source.parse("PAYEMS", pages)

    assert len(pages) == 2
    assert [r.value for r in parsed.rows] == [
        Decimal("157000"),
        Decimal("157100"),
        Decimal("157050"),
    ]


async def test_fetch_fails_when_observation_pages_run_short(make_client: Factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response())
        offset = int(request.url.params["offset"])
        rows = [] if offset else [{"date": "2024-01-01", "PAYEMS_20240202": "157000"}]
        return httpx.Response(200, json=_matrix_response(rows, count=5, offset=offset))

    source = _source(make_client(handler), page_limit=2)
    with pytest.raises(SourceError, match="empty page"):
        await source.fetch("PAYEMS")


async def test_retries_transient_errors_then_succeeds(make_client: Factory) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 2:
            return httpx.Response(429 if calls["n"] == 1 else 503)
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response())
        return httpx.Response(
            200,
            json=_matrix_response([{"date": "2024-01-01", "PAYEMS_20240202": "157000"}]),
        )

    source = _source(make_client(handler))
    pages = await source.fetch("PAYEMS")
    assert calls["n"] == 4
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


async def test_invalid_vintage_date_is_rejected(make_client: Factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"count": 1, "vintage_dates": ["not-a-date"]})

    source = _source(make_client(handler))
    with pytest.raises(SourceError, match="invalid vintage date"):
        await source.fetch("DGS10")


async def test_empty_vintage_list_is_rejected(make_client: Factory) -> None:
    source = _source(make_client(lambda r: httpx.Response(200, json=_vintages_response([]))))
    with pytest.raises(SourceError, match="no vintage dates"):
        await source.fetch("DGS10")


async def test_numeric_series_ids_use_xml_safe_vintage_column_prefix(
    make_client: Factory,
) -> None:
    source = _source(make_client(lambda r: httpx.Response(200, json={})))
    rows = source._normalize_vintage_matrix(
        "123ABC",
        [{"date": "2024-01-01", "_123ABC_20240202": "1.25"}],
        vintage_dates=["2024-02-02"],
    )
    assert rows == [{"date": "2024-01-01", "realtime_start": "2024-02-02", "value": "1.25"}]


async def test_invalid_date_only_matrix_row_is_rejected(make_client: Factory) -> None:
    source = _source(make_client(lambda r: httpx.Response(200, json={})))
    with pytest.raises(SourceError, match="invalid observation date"):
        source._normalize_vintage_matrix(
            "DGS10", [{"date": "not-a-date"}], vintage_dates=["2006-02-07"]
        )


async def test_invalid_vintage_column_is_rejected(make_client: Factory) -> None:
    source = _source(make_client(lambda r: httpx.Response(200, json={})))
    with pytest.raises(SourceError, match="invalid vintage column"):
        source._normalize_vintage_matrix(
            "DGS10",
            [{"date": "2024-01-01", "DGS10_not-a-date": "1.25"}],
            vintage_dates=["2024-02-02"],
        )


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


async def test_iter_batches_fetches_only_vintages_after_cursor(
    make_client: Factory,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/series/vintagedates"):
            return httpx.Response(200, json=_vintages_response())
        return httpx.Response(
            200,
            json=_matrix_response([{"date": "2024-01-01", "PAYEMS_20240405": "157050"}]),
        )

    source = _source(make_client(handler))
    batches = [
        batch async for batch in source.iter_batches("PAYEMS", {"last_vintage_date": "2024-03-08"})
    ]

    assert len(batches) == 1
    assert batches[0].batch_key == "fred-vintages:2024-04-05:2024-04-05"
    assert batches[0].cursor_after == {"last_vintage_date": "2024-04-05"}
    vintage_request = seen[0]
    assert vintage_request.url.params["realtime_start"] == "2024-03-08"
    await batches[0].fetch()
    observation_request = seen[1]
    assert observation_request.url.params["vintage_dates"] == "2024-04-05"
    assert observation_request.url.params["output_type"] == "3"


async def test_iter_batches_without_new_vintages_makes_no_observation_request(
    make_client: Factory,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_vintages_response())

    source = _source(make_client(handler))
    batches = [
        batch async for batch in source.iter_batches("PAYEMS", {"last_vintage_date": VINTAGES[-1]})
    ]

    assert batches == []
    assert len(seen) == 1
    assert seen[0].url.path.endswith("/series/vintagedates")
    assert seen[0].url.params["realtime_start"] == VINTAGES[-1]
