from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.publish.snapshot_archive import (
    MAX_ARCHIVED_REPORTS,
    _safe_report_path,
    store_and_materialize_report_history,
)


def test_safe_report_path_rejects_paths_outside_reports(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _safe_report_path(tmp_path, "../secret.txt")
    with pytest.raises(ValueError):
        _safe_report_path(tmp_path, "data/private.json")


async def test_report_history_keeps_unique_html_and_json_snapshots(
    tmp_path: Path, engine: AsyncEngine
) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM research_snapshot"))

    report_dir = tmp_path / "reports" / "2026" / "12" / "03"
    report_dir.mkdir(parents=True)
    first = report_dir / "macro_report_20261203T010000Z_a1.html"
    first.write_text("<html>first report</html>", encoding="utf-8")
    first_state = {"as_of": "2026-12-02", "composites": [{"name": "GROWTH", "value": 0.2}]}

    first_index = await store_and_materialize_report_history(
        engine,
        output_dir=tmp_path,
        as_of_date=date(2026, 12, 2),
        report_path=first,
        macro_state=first_state,
        metadata={"build": "first"},
    )
    assert len(first_index) == 1
    assert (tmp_path / first_index[0]["path"]).read_text(encoding="utf-8") == (
        "<html>first report</html>"
    )
    first_json = json.loads((tmp_path / first_index[0]["snapshot_path"]).read_text())
    assert first_json["macro_state"] == first_state
    assert first_json["metadata"] == {"build": "first"}

    second = report_dir / "macro_report_20261203T020000Z_b2.html"
    second.write_text("<html>second report</html>", encoding="utf-8")
    second_index = await store_and_materialize_report_history(
        engine,
        output_dir=tmp_path,
        as_of_date=date(2026, 12, 3),
        report_path=second,
        macro_state={"as_of": "2026-12-03"},
        metadata={"build": "second"},
    )
    assert len(second_index) == 2
    assert second_index[0]["path"] == "reports/2026/12/03/macro_report_20261203T020000Z_b2.html"
    assert (tmp_path / second_index[0]["snapshot_path"]).is_file()
    assert (tmp_path / "reports" / "index.json").is_file()
    assert MAX_ARCHIVED_REPORTS == 500


async def test_report_history_prunes_database_and_materialized_files_to_latest_500(
    tmp_path: Path, engine: AsyncEngine
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO research_snapshot (
                    as_of_date, generated_at, report_path, report_html, macro_state, metadata
                )
                SELECT
                    DATE '2020-01-01',
                    TIMESTAMPTZ '2020-01-01 00:00:00+00'
                        + legacy.snapshot_no * INTERVAL '1 second',
                    'reports/2020/01/01/legacy_'
                        || lpad(legacy.snapshot_no::text, 4, '0') || '.html',
                    '<html>legacy snapshot</html>',
                    jsonb_build_object('legacy_id', legacy.snapshot_no),
                    '{}'::jsonb
                FROM generate_series(1, 501) AS legacy(snapshot_no)
                """
            )
        )

    latest_report = tmp_path / "reports" / "2026" / "12" / "03" / "latest.html"
    latest_report.parent.mkdir(parents=True)
    latest_report.write_text("<html>latest report</html>", encoding="utf-8")

    index = await store_and_materialize_report_history(
        engine,
        output_dir=tmp_path,
        as_of_date=date(2026, 12, 3),
        report_path=latest_report,
        macro_state={"as_of": "2026-12-03"},
        metadata={"build": "latest"},
    )

    async with engine.connect() as conn:
        count = (await conn.execute(text("SELECT count(*) FROM research_snapshot"))).scalar_one()
        oldest_id = (
            await conn.execute(text("SELECT min(snapshot_id) FROM research_snapshot"))
        ).scalar_one()
        retained_legacy = (
            await conn.execute(
                text("SELECT count(*) FROM research_snapshot WHERE snapshot_id BETWEEN 1 AND 501")
            )
        ).scalar_one()
        latest_count = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM research_snapshot "
                    "WHERE report_path = 'reports/2026/12/03/latest.html'"
                )
            )
        ).scalar_one()

    assert MAX_ARCHIVED_REPORTS == 500
    assert count == 500
    assert oldest_id == 3
    assert retained_legacy == 499
    assert latest_count == 1
    assert len(index) == 500
    assert any(item["path"] == "reports/2026/12/03/latest.html" for item in index)
    assert len(list((tmp_path / "data" / "snapshots").glob("*.json"))) == 500
    assert len(list((tmp_path / "reports" / "2020").rglob("*.html"))) == 499
