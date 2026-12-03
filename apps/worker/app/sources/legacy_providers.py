"""Adapters for the legacy macro providers under the canonical vintage-aware ingest contract.

FRED remains on the native ALFRED adapter. The other providers expose observations
without a complete source-native vintage history in the current adapters. Their rows
are therefore tagged as first_observed and stamped with the UTC date Macro Cockpit
first retrieved the value. This is system knowledge history, not provider revision history.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from macro_engine.legacy_dashboard import (
    BIS_COUNTRIES,
    CFTC_SERIES,
    IMF_SERIES,
    OECD_COUNTRIES,
    YAHOO_SERIES,
    BisProvider,
    CftcProvider,
    FileCache,
    HttpClient,
    ImfProvider,
    OecdProvider,
    YahooProvider,
    yahoo_series_key,
)

from app.core.errors import DataValidationError, SourceError
from app.quality.validators import validate_rows
from app.sources.base import Observation, ParsedRow, ParsedSeries, Source

logger = logging.getLogger(__name__)


class LegacyProviderSource(Source):
    """Adapt one existing provider batch into individual immutable series."""

    vintage_method = "first_observed"

    def __init__(
        self,
        *,
        source_id: str,
        series_keys: dict[str, str],
        loader: Callable[[], dict[str, Any]],
        timeout_seconds: float = 90.0,
    ) -> None:
        self.source_id = source_id
        self._series_keys = dict(series_keys)
        self._loader = loader
        self._loaded: dict[str, Any] | None = None
        self._load_error: SourceError | None = None
        self._load_lock = asyncio.Lock()
        self._timeout_seconds = timeout_seconds

    async def fetch(self, source_code: str) -> list[dict[str, Any]]:
        if source_code not in self._series_keys:
            raise SourceError(f"{self.source_id}: unknown source code {source_code!r}")
        async with self._load_lock:
            if self._load_error is not None:
                raise SourceError(
                    f"{self.source_id}: provider batch already failed in this run"
                ) from self._load_error
            if self._loaded is None:
                try:
                    self._loaded = await asyncio.wait_for(
                        asyncio.to_thread(self._loader), timeout=self._timeout_seconds
                    )
                except TimeoutError:
                    self._load_error = SourceError(f"{self.source_id}: provider batch timed out")
                    raise self._load_error from None
                except Exception as exc:
                    self._load_error = SourceError(
                        f"{self.source_id}: provider batch failed ({type(exc).__name__})"
                    )
                    raise self._load_error from None

        result_key = self._series_keys[source_code]
        series = self._loaded.get(result_key)
        if series is None:
            raise SourceError(
                f"{self.source_id}: no data for {source_code} (provider key {result_key})"
            )

        observations: list[dict[str, str]] = []
        for item in series.values:
            try:
                raw_value = str(item.value)
                value = Decimal(raw_value)
            except (InvalidOperation, TypeError, ValueError):
                continue
            if not value.is_finite():
                continue
            observations.append({"date": item.date.date().isoformat(), "value": format(value, "f")})
        if not observations:
            raise SourceError(f"{self.source_id}: no usable observations for {source_code}")
        return [
            {
                "retrieved_on": datetime.now(UTC).date().isoformat(),
                "observations": observations,
            }
        ]

    def parse(self, source_code: str, payload: list[dict[str, Any]]) -> ParsedSeries:
        if len(payload) != 1 or not isinstance(payload[0].get("observations"), list):
            raise DataValidationError(f"{source_code}: malformed provider payload")
        try:
            first_seen = date.fromisoformat(str(payload[0]["retrieved_on"]))
        except (KeyError, TypeError, ValueError):
            raise DataValidationError(f"{source_code}: missing retrieval date") from None

        rows: list[ParsedRow] = []
        fetched = 0
        skipped_missing = 0
        skipped_future = 0
        today = datetime.now(UTC).date()
        for item in payload[0]["observations"]:
            fetched += 1
            try:
                obs_date = date.fromisoformat(str(item["date"]))
                value = Decimal(str(item["value"]))
            except (KeyError, TypeError, ValueError, InvalidOperation):
                skipped_missing += 1
                continue
            if not value.is_finite():
                skipped_missing += 1
                continue
            # IMF WEO contains forecasts beyond the current date. They are not
            # stored as realised observations in this database.
            if obs_date > today:
                skipped_future += 1
                continue
            rows.append(ParsedRow(obs_date=obs_date, vintage_date=first_seen, value=value))
        return ParsedSeries(
            rows=tuple(rows),
            rows_fetched=fetched,
            rows_skipped_missing=skipped_missing,
            rows_skipped_future=skipped_future,
        )

    def validate(self, source_code: str, parsed: ParsedSeries, today: date) -> None:
        validate_rows(source_code, parsed.rows, today=today)

    def to_observations(self, series_id: str, parsed: ParsedSeries) -> list[Observation]:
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


def _batch_loader(provider: Any) -> Callable[[], dict[str, Any]]:
    """Create a precisely typed loader for a legacy provider's batch result."""

    def load() -> dict[str, Any]:
        result = provider.fetch("macro-cockpit")
        return cast(dict[str, Any], result.series)

    return load


def build_legacy_sources(
    *,
    cache_dir: Any,
    enable_yahoo: bool = True,
    enable_bis: bool = True,
    enable_imf: bool = False,
    imf_api_key: str | None = None,
    enable_cftc: bool = True,
    enable_oecd: bool = True,
) -> list[LegacyProviderSource]:
    """Build Yahoo, BIS, IMF, CFTC and OECD adapters from the migrated catalogue.

    Each provider is loaded once per worker process. The ingest pipeline then
    persists each returned series through the same validation and append-only
    observation writer used by FRED.
    """
    http = HttpClient(timeout=30.0, retries=3)
    cache = FileCache(cache_dir)
    ttl = {"D": 6 * 3600, "W": 24 * 3600, "M": 24 * 3600, "Q": 7 * 86400, "A": 30 * 86400}
    sources: list[LegacyProviderSource] = []

    if enable_yahoo:
        provider = YahooProvider(http, cache, YAHOO_SERIES, ttl)
        mapping = {spec.symbol: (yahoo_series_key(spec.symbol)) for spec in YAHOO_SERIES}
        sources.append(
            LegacyProviderSource(
                source_id="yahoo",
                series_keys=mapping,
                loader=_batch_loader(provider),
            )
        )

    if enable_bis:
        provider = BisProvider(http, cache, BIS_COUNTRIES, ttl)
        mapping = {cc: f"BIS_{cc}" for cc in BIS_COUNTRIES}
        sources.append(
            LegacyProviderSource(
                source_id="bis",
                series_keys=mapping,
                loader=_batch_loader(provider),
            )
        )

    if enable_imf and imf_api_key:
        provider = ImfProvider(http, cache, IMF_SERIES, ttl, api_key=imf_api_key)
        mapping = {
            spec.key: f"IMF_{spec.dataflow}_{spec.key.replace('.', '_')}" for spec in IMF_SERIES
        }
        sources.append(
            LegacyProviderSource(
                source_id="imf",
                series_keys=mapping,
                loader=_batch_loader(provider),
            )
        )
    elif enable_imf and not imf_api_key:
        logger.warning("IMF ingestion is enabled but IMF_SDMX_SUBSCRIPTION_KEY is not set")

    if enable_cftc:
        provider = CftcProvider(http, cache, CFTC_SERIES, ttl)
        mapping = {
            f"{index:02d}:{spec.report_type}:{spec.market_contains}": (
                f"CFTC_{spec.report_type}_{spec.label.replace(' ', '_')}"
            )
            for index, spec in enumerate(CFTC_SERIES)
        }
        sources.append(
            LegacyProviderSource(
                source_id="cftc",
                series_keys=mapping,
                loader=_batch_loader(provider),
            )
        )

    if enable_oecd:
        provider = OecdProvider(http, cache, OECD_COUNTRIES, ttl)
        mapping = {cc: f"OECD_CLI_{cc}" for cc in OECD_COUNTRIES}
        sources.append(
            LegacyProviderSource(
                source_id="oecd",
                series_keys=mapping,
                loader=_batch_loader(provider),
            )
        )
    return sources
