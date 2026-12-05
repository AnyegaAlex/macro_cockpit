from __future__ import annotations

from typing import Any

import pytest

from macro_engine.legacy_dashboard import CFTC_SERIES, CftcProvider, CftcSpec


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

    def get(self, key: str) -> Any | None:
        return self.values.get(key)

    def set(self, key: str, value: Any, ttl: int) -> None:
        self.values[key] = value


class _Http:
    def __init__(self, rows: dict[str, list[dict[str, Any]]]) -> None:
        self.rows = rows
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, *, params: dict[str, Any], headers: dict[str, str]) -> _Response:
        dataset = url.rsplit("/", 1)[-1].removesuffix(".json")
        rows = self.rows[dataset]
        self.calls.append(params)
        if "$select" in params:
            return _Response([{"row_count": str(len(rows))}])
        offset = int(params["$offset"])
        limit = int(params["$limit"])
        return _Response(rows[offset : offset + limit])


def _row(spec: CftcSpec, report_date: str, market_name: str) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": f"{spec.code}-{report_date}",
        "cftc_contract_market_code": spec.code,
        "market_and_exchange_names": market_name,
        "report_date_as_yyyy_mm_dd": report_date,
    }
    if spec.report_type == "tff":
        row.update({"lev_money_positions_long": "120", "lev_money_positions_short": "70"})
    else:
        row.update({"m_money_positions_long": "220", "m_money_positions_short": "90"})
    return row


def _provider(
    specs: tuple[CftcSpec, ...],
    rows: dict[str, list[dict[str, Any]]],
) -> tuple[CftcProvider, _Http]:
    http = _Http(rows)
    provider = CftcProvider(
        http=http,  # type: ignore[arg-type]
        cache=_Cache(),
        specs=specs,
        cache_ttl={"W": 86_400},
    )
    return provider, http


def test_all_fourteen_registered_contracts_are_pinned_and_unique() -> None:
    assert len(CFTC_SERIES) == 14
    assert all(spec.code for spec in CFTC_SERIES)
    for report_type in {"tff", "disagg"}:
        codes = [spec.code for spec in CFTC_SERIES if spec.report_type == report_type]
        assert len(codes) == len(set(codes))


def test_fetch_combines_market_name_changes_and_returns_all_fourteen_series() -> None:
    datasets: dict[str, list[dict[str, Any]]] = {"gpe5-46if": [], "72hh-3qpy": []}
    changed_codes = {"13874A", "067651", "085692"}
    for index, spec in enumerate(CFTC_SERIES):
        dataset = "gpe5-46if" if spec.report_type == "tff" else "72hh-3qpy"
        if spec.code in changed_codes:
            datasets[dataset].append(_row(spec, "2022-02-01", "HISTORICAL CONTRACT NAME"))
            datasets[dataset].append(_row(spec, "2022-02-08", "CURRENT CONTRACT NAME"))
        else:
            datasets[dataset].append(
                _row(spec, "2026-12-01", f"{spec.market_contains} - EXCHANGE")
            )

    provider, http = _provider(CFTC_SERIES, datasets)
    result = provider.fetch("test-run")

    assert len(result.series) == 14
    for spec in CFTC_SERIES:
        key = f"CFTC_{spec.report_type}_{spec.label.replace(' ', '_')}"
        assert key in result.series
        values = result.series[key].values
        if spec.code in changed_codes:
            assert [value.date.date().isoformat() for value in values] == [
                "2022-02-01",
                "2022-02-08",
            ]
            assert len({value.date for value in values}) == 2
        else:
            assert len(values) == 1

    # One count query and one data page per dataset.
    assert len(http.calls) == 4
    assert all("$where" in call for call in http.calls)
    assert all("cftc_contract_market_code IN" in call["$where"] for call in http.calls)


def test_soc_data_pages_are_reconciled_across_offsets() -> None:
    spec = CftcSpec("tff", "TEST", "Test positioning", code="999999")
    rows = [
        _row(spec, f"2026-01-0{day}", "TEST - EXCHANGE")
        for day in range(1, 4)
    ]
    provider, http = _provider((spec,), {"gpe5-46if": rows})
    provider.PAGE_SIZE = 2

    fetched = provider._fetch_rows("tff", (spec,), "test-run")

    assert len(fetched) == 3
    pages = [call for call in http.calls if "$offset" in call]
    assert [call["$offset"] for call in pages] == [0, 2]


def test_short_page_before_expected_count_fails_closed() -> None:
    spec = CftcSpec("tff", "TEST", "Test positioning", code="999999")
    rows = [_row(spec, "2026-01-01", "TEST - EXCHANGE")]
    provider, http = _provider((spec,), {"gpe5-46if": rows})
    provider.PAGE_SIZE = 2

    # The API's count query claims three records, but the page returns one.
    http.rows["gpe5-46if"] = rows
    original_get = http.get

    def inconsistent_get(url: str, *, params: dict[str, Any], headers: dict[str, str]) -> _Response:
        if "$select" in params:
            http.calls.append(params)
            return _Response([{"row_count": "3"}])
        return original_get(url, params=params, headers=headers)

    http.get = inconsistent_get  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="incomplete page"):
        provider._fetch_rows("tff", (spec,), "test-run")


def test_duplicate_report_date_for_same_contract_fails() -> None:
    spec = CftcSpec("tff", "TEST", "Test positioning", code="999999")
    rows = [
        _row(spec, "2026-01-01", "OLD MARKET NAME"),
        _row(spec, "2026-01-01", "NEW MARKET NAME"),
    ]
    provider, _ = _provider((spec,), {"gpe5-46if": rows})

    with pytest.raises(RuntimeError, match="duplicate report date"):
        provider._series_from_markets(
            {spec.code: rows}, spec, "test-run"
        )


def test_missing_position_field_fails_instead_of_silently_dropping_row() -> None:
    spec = CftcSpec("disagg", "TEST", "Test positioning", code="999999")
    row = _row(spec, "2026-01-01", "TEST - EXCHANGE")
    row["m_money_positions_short"] = None
    provider, _ = _provider((spec,), {"72hh-3qpy": [row]})

    with pytest.raises(RuntimeError, match="missing long/short position"):
        provider._series_from_markets({spec.code: [row]}, spec, "test-run")


def test_missing_contract_series_fails_provider_instead_of_partial_success() -> None:
    spec = CftcSpec("tff", "TEST", "Test positioning", code="999999")
    provider, _ = _provider((spec,), {"gpe5-46if": []})

    with pytest.raises(RuntimeError, match="zero matching rows"):
        provider.fetch("test-run")
