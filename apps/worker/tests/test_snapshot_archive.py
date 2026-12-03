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
