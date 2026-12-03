"""Persist and reconstruct the bounded HTML and JSON research archive."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, date
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

_INSERT_SNAPSHOT = text(
    """
    INSERT INTO research_snapshot (
        as_of_date, report_path, report_html, macro_state, metadata
    )
    VALUES (
        :as_of_date, :report_path, :report_html,
        CAST(:macro_state AS jsonb), CAST(:metadata AS jsonb)
    )
    ON CONFLICT (report_path) DO NOTHING
    """
)

_PRUNE_SNAPSHOTS = text(
    """
    DELETE FROM research_snapshot
    WHERE snapshot_id NOT IN (
        SELECT snapshot_id
        FROM research_snapshot
        ORDER BY generated_at DESC, snapshot_id DESC
        LIMIT :limit
    )
    """
)

_SELECT_SNAPSHOTS = text(
    """
    SELECT snapshot_id, as_of_date, generated_at, report_path, report_html,
           macro_state, metadata
    FROM research_snapshot
    ORDER BY generated_at DESC, snapshot_id DESC
    LIMIT :limit
    """
)

MAX_ARCHIVED_REPORTS = 500


def _safe_report_path(output_dir: Path, relative_path: str) -> Path:
    """Resolve only relative paths rooted under reports/."""
    relative = Path(relative_path)
    if (
        relative.is_absolute()
        or not relative.parts
        or relative.parts[0] != "reports"
        or ".." in relative.parts
    ):
        raise ValueError(f"Invalid stored report path: {relative_path!r}")
    target = (output_dir / relative).resolve()
    root = output_dir.resolve()
    if root not in target.parents:
        raise ValueError(f"Stored report path escapes output directory: {relative_path!r}")
    return target


def _json_value(value: Any) -> Any:
    """Normalize JSONB values returned by the database driver."""
    return json.loads(value) if isinstance(value, str) else value


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    temp.replace(path)


async def store_and_materialize_report_history(
    engine: AsyncEngine,
    *,
    output_dir: Path,
    as_of_date: date,
    report_path: Path,
    macro_state: dict[str, Any],
    metadata: dict[str, Any],
) -> list[dict[str, Any]]:
    """Persist one report, retain the latest 500, and rebuild HTML/JSON downloads."""
    relative_path = report_path.relative_to(output_dir).as_posix()
    if not relative_path.startswith("reports/"):
        raise ValueError("Research reports must be stored below reports/")
    report_html = report_path.read_text(encoding="utf-8")
    async with engine.begin() as conn:
        await conn.execute(
            _INSERT_SNAPSHOT,
            {
                "as_of_date": as_of_date,
                "report_path": relative_path,
                "report_html": report_html,
                "macro_state": json.dumps(macro_state, ensure_ascii=False, allow_nan=False),
                "metadata": json.dumps(metadata, ensure_ascii=False, allow_nan=False),
            },
        )
        await conn.execute(_PRUNE_SNAPSHOTS, {"limit": MAX_ARCHIVED_REPORTS})

    async with engine.connect() as conn:
        result = await conn.execute(_SELECT_SNAPSHOTS, {"limit": MAX_ARCHIVED_REPORTS})
        snapshots = list(result.mappings())

    reports_dir = output_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    snapshots_dir = output_dir / "data" / "snapshots"
    snapshots_dir.mkdir(parents=True, exist_ok=True)

    for child in reports_dir.iterdir():
        if child.is_dir() and child.name.isdigit() and len(child.name) == 4:
            shutil.rmtree(child)
    for child in snapshots_dir.glob("*.json"):
        child.unlink()

    index: list[dict[str, Any]] = []
    for snapshot in snapshots:
        snapshot_id = int(snapshot["snapshot_id"])
        relative_report = str(snapshot["report_path"])
        target = _safe_report_path(output_dir, relative_report)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_report = target.with_suffix(target.suffix + ".tmp")
        temp_report.write_text(str(snapshot["report_html"]), encoding="utf-8")
        temp_report.replace(target)

        generated_at = snapshot["generated_at"]
        if generated_at.tzinfo is None:
            generated_at = generated_at.replace(tzinfo=UTC)
        stamp = generated_at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
        snapshot_relative = f"data/snapshots/snapshot_{stamp}_{snapshot_id}.json"
        snapshot_payload = {
            "snapshot_id": snapshot_id,
            "as_of": snapshot["as_of_date"].isoformat(),
            "generated_at": generated_at.isoformat(),
            "macro_state": _json_value(snapshot["macro_state"]),
            "metadata": _json_value(snapshot["metadata"]),
        }
        _write_json(output_dir / snapshot_relative, snapshot_payload)

        index.append(
            {
                "snapshot_id": snapshot_id,
                "path": relative_report,
                "snapshot_path": snapshot_relative,
                "name": target.name,
                "as_of": snapshot["as_of_date"].isoformat(),
                "generated_at": generated_at.isoformat(),
                "modified_at": generated_at.isoformat(),
                "size_bytes": target.stat().st_size,
            }
        )

    _write_json(reports_dir / "index.json", index)
    return index
