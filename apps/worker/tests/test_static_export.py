from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from macro_engine.legacy_dashboard import Observation, Series
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.licensing.rights import PublicationRightsError
from app.publish.static_site import (
    _append_report_attribution,
    export_research_outputs,
    load_vintage_series,
)

ROOT = Path(__file__).resolve().parents[3]


async def test_load_vintage_series_filters_observation_and_vintage_dates(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO source (source_id, name, api_endpoint, rate_limit_per_min)
                VALUES ('test', 'Test source', 'https://example.invalid', 60)
                """
            )
        )
        await conn.execute(
            text(
                """
                INSERT INTO series (
                    series_id, source_id, source_code, name, unit, frequency,
                    seasonal_adj, geography, category, vintage_method
                )
                VALUES (
                    'test.PIT_TEST', 'test', 'PIT_TEST', 'PIT test series', 'idx',
                    'D', 'NA', 'global', 'test', 'provider'
                )
                """
            )
        )
        run_id = (
            await conn.execute(
                text("INSERT INTO ingestion_run (source_id) VALUES ('test') RETURNING run_id")
            )
        ).scalar_one()
        await conn.execute(
            text(
                """
                INSERT INTO observation (
                    series_id, obs_date, vintage_date, value, ingestion_run_id
                )
                VALUES
                    ('test.PIT_TEST', '2026-12-01', '2026-12-01', 10, :run_id),
                    ('test.PIT_TEST', '2026-12-01', '2026-12-02', 11, :run_id),
                    ('test.PIT_TEST', '2026-12-01', '2026-12-04', 12, :run_id),
                    ('test.PIT_TEST', '2026-12-02', '2026-12-02', 20, :run_id),
                    ('test.PIT_TEST', '2026-12-04', '2026-12-02', 99, :run_id)
                """
            ),
            {"run_id": run_id},
        )

    series_by_id, latest = await load_vintage_series(engine, as_of=date(2026, 12, 3))

    loaded = series_by_id["PIT_TEST"].values
    assert [(item.date.date(), item.value) for item in loaded] == [
        (date(2026, 12, 1), 11.0),
        (date(2026, 12, 2), 20.0),
    ]
    assert latest[0]["observation_date"] == "2026-12-02"
    assert latest[0]["vintage_date"] == "2026-12-02"
    assert latest[0]["value"] == 20.0


def test_static_export_writes_manifest_and_downloadable_snapshots(tmp_path: Path) -> None:
    as_of = date(2026, 12, 3)
    values = [
        Observation(
            datetime.combine(as_of - timedelta(days=days), datetime.min.time(), UTC),
            4.0 + days / 100,
            vintage_date=as_of - timedelta(days=days),
        )
        for days in range(35, -1, -1)
    ]
    series = {
        "DGS10": Series(
            id="DGS10",
            label="UST 10Y",
            frequency="D",
            unit="%",
            source="fred",
            values=values,
            vintage_method="provider",
        )
    }
    latest = [
        {
            "series_id": "fred.DGS10",
            "source_id": "fred",
            "source_code": "DGS10",
            "name": "UST 10Y",
            "unit": "%",
            "frequency": "D",
            "category": "rates",
            "vintage_method": "provider",
            "observation_date": as_of.isoformat(),
            "vintage_date": as_of.isoformat(),
            "value": 4.0,
            "age_days": 0,
            "freshness": "up",
        }
    ]
    report = tmp_path / "reports" / "latest.html"
    report.parent.mkdir(parents=True)
    report.write_text("<html>snapshot</html>", encoding="utf-8")

    manifest = export_research_outputs(
        output_dir=tmp_path,
        as_of=as_of,
        series=series,
        latest_series=latest,
        report_path=report,
        source_catalog=[
            {
                "source_id": "imf",
                "name": "International Monetary Fund",
                "source_status": "active",
                "last_sync_at": None,
                "last_run_status": "failed",
                "last_run_started_at": "2026-12-03T06:00:00+00:00",
                "last_run_finished_at": "2026-12-03T06:00:05+00:00",
                "rows_fetched": 0,
                "rows_inserted": 0,
                "rows_skipped_missing": 0,
                "rows_skipped_future": 0,
            }
        ],
    )

    assert manifest["series_count"] == 1
    assert manifest["raw_observation_history_public"] is False
    assert manifest["vintage_method_counts"] == {"provider": 1}
    assert not (tmp_path / "data" / "series_latest.csv").exists()
    assert not (tmp_path / "data" / "series_latest.json").exists()
    assert (tmp_path / "data" / "composites_history.csv").is_file()
    assert (tmp_path / "data" / "composites_history_metadata.json").is_file()
    assert (tmp_path / "data" / "source_attribution.json").is_file()
    assert (tmp_path / "data" / "publication_rights.json").is_file()
    assert manifest["publication_clearance"]["cleared"] is False

    state = json.loads((tmp_path / "data" / "macro_state.json").read_text())
    assert state["as_of"] == as_of.isoformat()
    assert state["source_count"] == 2
    assert state["history_basis"] == (
        f"latest vintage available on {as_of.isoformat()} for each observation date"
    )
    provider_health = json.loads((tmp_path / "data" / "provider_health.json").read_text())
    assert provider_health["providers"]["imf"]["series"] == 0
    assert provider_health["providers"]["fred"]["fresh"] == 1
    assert provider_health["providers"]["fred"]["stale"] == 0
    assert provider_health["providers"]["imf"]["last_run_status"] == "failed"
    assert provider_health["rights"]["providers"]["fred"]["release_cleared"] is False
    source_attribution = json.loads((tmp_path / "data" / "source_attribution.json").read_text())
    assert source_attribution["series"][0]["series_id"] == "fred.DGS10"
    assert source_attribution["series"][0]["citation_status"] == "original_source_unverified"

    gate_script = ROOT / "scripts" / "ops" / "check_publication_rights.py"
    rights_manifest_path = tmp_path / "data" / "publication_rights.json"
    # Run the repository's fixed gate script against the actual publisher output.
    gate_result = subprocess.run(  # noqa: S603
        [sys.executable, str(gate_script), str(rights_manifest_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert gate_result.returncode == 1
    assert "Public deployment blocked" in gate_result.stderr
    assert "fred.DGS10" in gate_result.stderr

    with pytest.raises(PublicationRightsError, match="raw provider-level"):
        export_research_outputs(
            output_dir=tmp_path,
            as_of=as_of,
            series=series,
            latest_series=latest,
            report_path=report,
            allow_raw_series_exports=True,
        )
    assert not (tmp_path / "data" / "series_latest.csv").exists()
    assert not (tmp_path / "data" / "series_latest.json").exists()


def test_report_attribution_section_escapes_citations_and_lists_rights(tmp_path: Path) -> None:
    report = tmp_path / "report.html"
    report.write_text("<html><body><h1>Research</h1></body></html>", encoding="utf-8")
    attribution = {
        "registry_version": "2026-12-05.1",
        "transformation_disclosure": "Derived measures, not verbatim provider records.",
        "publication_clearance": {
            "cleared": False,
            "blocked_series_count": 1,
        },
        "providers": [
            {
                "source_id": "fred",
                "provider_name": "FRED / ALFRED",
                "terms_urls": [
                    "https://fred.stlouisfed.org/legal/terms/",
                    "https://fred.stlouisfed.org/docs/api/terms_of_use.html",
                ],
                "required_notice": (
                    "This product uses the FRED® API but is not endorsed or certified "
                    "by the Federal Reserve Bank of St. Louis."
                ),
                "automated_access_status": "api_key_required_terms_apply",
                "storage_archiving_status": "blocked_pending_written_clarification",
                "ai_or_software_development_status": "blocked_pending_written_clarification",
                "additional_provider_restrictions": (
                    "FRED API storage and software development terms need written clarification."
                ),
                "license_name": "FRED/ALFRED API terms and series copyright classes",
            }
        ],
        "composite_lineage": [
            {
                "name": "GROWTH",
                "method": "Five-year rolling standardisation and weighted aggregation.",
                "component_transformations": [
                    {"series_id": "fred.GDPC1", "transform": "qoq_ann", "weight": 1.0},
                    {"series_id": "fred.INDPRO", "transform": "yoy", "weight": 1.0},
                ],
            }
        ],
        "series": [
            {
                "source_id": "fred",
                "series_id": "fred.DGS10",
                "series_name": "Treasury <10Y> Rate",
                "license_name": "FRED/ALFRED API terms and series copyright classes",
                "citation_text": "Original source <script>alert(1)</script> not verified.",
                "citation_status": "original_source_unverified",
                "operational_release_gate": "blocked_pending_written_clarification",
                "additional_rightsholder": "ICE Data Indices, LLC",
                "copyright_classification": "copyrighted_pre_approval_required",
                "additional_restrictions": "Internal use only; prior written permission required.",
                "source_url": "https://fred.stlouisfed.org/series/DGS10",
                "terms_url": "https://fred.stlouisfed.org/legal/terms/",
            }
        ],
    }

    _append_report_attribution(report, attribution)
    first = report.read_text(encoding="utf-8")
    assert "Data Sources and Citations" in first
    assert "not verbatim provider records" in first
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in first
    assert "Treasury &lt;10Y&gt; Rate" in first
    assert "blocked_pending_written_clarification" in first
    assert "Series-level rights" in first
    assert "ICE Data Indices, LLC" in first
    assert "Internal use only" in first
    assert "Composite input lineage" in first
    assert "Official terms 1" in first
    assert "Official terms 2" in first
    assert "not endorsed or certified" in first
    assert "Provider use conditions" in first
    assert "Licence/terms" in first
    assert "FRED/ALFRED API terms and series copyright classes" in first
    assert "Automated access" in first
    assert "Storage / archiving" in first
    assert "FRED API storage and software development terms need written clarification." in first
    assert "fred.GDPC1" in first
    assert "qoq_ann" in first
    assert first.count('id="data-sources-and-citations"') == 1

    _append_report_attribution(report, attribution)
    second = report.read_text(encoding="utf-8")
    assert second.count('id="data-sources-and-citations"') == 1
