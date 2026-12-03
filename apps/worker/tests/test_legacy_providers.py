from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import SourceError
from app.sources.legacy_providers import LegacyProviderSource


def _source() -> LegacyProviderSource:
    return LegacyProviderSource(
        source_id="test_provider",
        series_keys={"TEST": "TEST_SERIES"},
        loader=lambda: {},
    )


def test_first_observed_adapter_assigns_system_retrieval_vintage() -> None:
    source = _source()
    today = datetime.now(UTC).date()
    parsed = source.parse(
        "TEST",
        [
            {
                "retrieved_on": today.isoformat(),
                "observations": [
                    {"date": (today - timedelta(days=2)).isoformat(), "value": "1.25"}
                ],
            }
        ],
    )
    assert source.vintage_method == "first_observed"
    assert parsed.rows_fetched == 1
    assert parsed.rows_skipped_future == 0
    assert parsed.rows[0].vintage_date == today
    assert parsed.rows[0].value == Decimal("1.25")


def test_future_forecasts_are_not_stored_as_realised_observations() -> None:
    source = _source()
    today = datetime.now(UTC).date()
    parsed = source.parse(
        "TEST",
        [
            {
                "retrieved_on": today.isoformat(),
                "observations": [
                    {"date": (today - timedelta(days=1)).isoformat(), "value": "2"},
                    {"date": (today + timedelta(days=30)).isoformat(), "value": "3"},
                ],
            }
        ],
    )
    assert len(parsed.rows) == 1
    assert parsed.rows_skipped_future == 1
    source.validate("TEST", parsed, today)


def test_first_observed_adapter_deduplicates_exact_observations() -> None:
    source = _source()
    today = datetime.now(UTC).date()
    parsed = source.parse(
        "TEST",
        [
            {
                "retrieved_on": today.isoformat(),
                "observations": [
                    {"date": (today - timedelta(days=1)).isoformat(), "value": "4.0"},
                    {"date": (today - timedelta(days=1)).isoformat(), "value": "4.0"},
                ],
            }
        ],
    )
    observations = source.to_observations("test_provider.TEST", parsed)
    assert len(observations) == 1
    assert observations[0].vintage_date == today
    assert observations[0].series_id == "test_provider.TEST"


def test_provider_factory_exposes_configured_sources_without_network_calls(tmp_path: Path) -> None:
    from app.sources.legacy_providers import build_legacy_sources

    sources = build_legacy_sources(
        cache_dir=tmp_path,
        enable_yahoo=True,
        enable_bis=True,
        imf_api_key="test-imf-key",
        enable_imf=True,
        enable_cftc=True,
        enable_oecd=True,
    )
    assert {source.source_id for source in sources} == {"yahoo", "bis", "imf", "cftc", "oecd"}

    from app.ingest.registry import load_registry

    manifest = Path(__file__).resolve().parents[3] / "packages" / "series-registry" / "series.json"
    registry = load_registry(manifest)
    for source in sources:
        registered_codes = {
            item.source_code for item in registry.series_for_source(source.source_id)
        }
        assert registered_codes == set(source._series_keys)
        assert {item.vintage_method for item in registry.series_for_source(source.source_id)} == {
            source.vintage_method
        }

    without_imf = build_legacy_sources(
        cache_dir=tmp_path / "no-imf",
        enable_yahoo=False,
        enable_bis=False,
        enable_imf=False,
        imf_api_key="test-imf-key",
        enable_cftc=False,
        enable_oecd=False,
    )
    assert without_imf == []


def test_imf_requires_explicit_enablement_and_subscription_key(tmp_path: Path) -> None:
    from app.sources.legacy_providers import build_legacy_sources

    disabled_by_default = build_legacy_sources(
        cache_dir=tmp_path / "default",
        enable_yahoo=False,
        enable_bis=False,
        enable_cftc=False,
        enable_oecd=False,
        imf_api_key="available-but-not-approved",
    )
    assert disabled_by_default == []

    enabled_without_key = build_legacy_sources(
        cache_dir=tmp_path / "missing-key",
        enable_yahoo=False,
        enable_bis=False,
        enable_imf=True,
        imf_api_key=None,
        enable_cftc=False,
        enable_oecd=False,
    )
    assert enabled_without_key == []

    approved_with_key = build_legacy_sources(
        cache_dir=tmp_path / "approved",
        enable_yahoo=False,
        enable_bis=False,
        enable_imf=True,
        imf_api_key="approved-test-key",
        enable_cftc=False,
        enable_oecd=False,
    )
    assert [source.source_id for source in approved_with_key] == ["imf"]


@pytest.mark.asyncio
async def test_failed_batch_is_not_retried_for_every_series() -> None:
    attempts = 0

    def failing_loader() -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("provider unavailable")

    source = LegacyProviderSource(
        source_id="test_provider",
        series_keys={"A": "SERIES_A", "B": "SERIES_B"},
        loader=failing_loader,
    )
    for key in ("A", "B"):
        with pytest.raises(SourceError):
            await source.fetch(key)
    assert attempts == 1


def test_worker_settings_default_to_imf_disabled() -> None:
    from app.core.config import WorkerSettings

    settings = WorkerSettings(
        database_url="postgresql://worker:secret@localhost:5432/cockpit_test",
        _env_file=None,
    )
    assert settings.enable_imf is False
