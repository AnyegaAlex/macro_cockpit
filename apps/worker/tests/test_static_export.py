from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from macro_engine.legacy_dashboard import Observation, Series
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.publish.static_site import export_research_outputs, load_vintage_series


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

    raw_manifest = export_research_outputs(
        output_dir=tmp_path,
        as_of=as_of,
        series=series,
        latest_series=latest,
        report_path=report,
        allow_raw_series_exports=True,
    )
    exported = json.loads((tmp_path / "data" / "series_latest.json").read_text())
    assert raw_manifest["raw_series_export_available"] is True
    assert (tmp_path / "data" / "series_latest.csv").is_file()
    assert exported[0]["vintage_method"] == "provider"
