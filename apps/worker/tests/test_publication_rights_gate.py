from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "ops" / "check_publication_rights.py"


def run_gate(path: Path) -> subprocess.CompletedProcess[str]:
    # This invokes the fixed repository script with a temporary manifest path.
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_publication_gate_blocks_current_unapproved_manifest(tmp_path: Path) -> None:
    manifest = {
        "schema_version": 1,
        "registry_version": "2026-12-05.1",
        "series_count": 1,
        "publication_clearance": {
            "status": "blocked",
            "cleared": False,
            "blocked_series_count": 1,
            "blockers": [{"series_id": "fred.DGS10", "source_id": "fred"}],
        },
    }
    path = tmp_path / "publication_rights.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")

    result = run_gate(path)

    assert result.returncode == 1
    assert "Public deployment blocked" in result.stderr
    assert "fred.DGS10" in result.stderr


def test_publication_gate_accepts_only_approved_zero_blocker_manifest(tmp_path: Path) -> None:
    manifest = {
        "schema_version": 1,
        "registry_version": "2026-12-05.1",
        "series_count": 2,
        "publication_clearance": {
            "status": "approved",
            "cleared": True,
            "blocked_series_count": 0,
            "blockers": [],
        },
    }
    path = tmp_path / "publication_rights.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")

    result = run_gate(path)

    assert result.returncode == 0
    assert "Publication rights check passed" in result.stdout


def test_publication_gate_fails_closed_when_manifest_is_missing_or_incomplete(
    tmp_path: Path,
) -> None:
    missing_path = tmp_path / "missing.json"
    assert run_gate(missing_path).returncode == 1

    path = tmp_path / "incomplete.json"
    path.write_text(json.dumps({"schema_version": 1, "registry_version": "v1"}), encoding="utf-8")
    result = run_gate(path)
    assert result.returncode == 1
    assert "no clearance decision" in result.stderr
