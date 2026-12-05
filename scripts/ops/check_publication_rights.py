#!/usr/bin/env python3
"""Fail closed when a built site does not include explicit publication clearance."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1:
        print("Usage: check_publication_rights.py PATH_TO_PUBLICATION_RIGHTS_JSON", file=sys.stderr)
        return 2
    path = Path(args[0])
    try:
        payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"::error::Cannot read publication-rights manifest: {exc}", file=sys.stderr)
        return 1

    if payload.get("schema_version") != 1 or not payload.get("registry_version"):
        print(
            "::error::Missing or unsupported publication-rights manifest version",
            file=sys.stderr,
        )
        return 1
    clearance = payload.get("publication_clearance")
    if not isinstance(clearance, dict):
        print("::error::Publication-rights manifest has no clearance decision", file=sys.stderr)
        return 1

    blockers = clearance.get("blockers")
    blocked_count = clearance.get("blocked_series_count")
    series_count = payload.get("series_count")
    cleared = (
        isinstance(series_count, int)
        and series_count > 0
        and clearance.get("cleared") is True
        and clearance.get("status") == "approved"
    )
    if (
        not cleared
        or not isinstance(blockers, list)
        or not isinstance(blocked_count, int)
        or blocked_count != len(blockers)
        or blocked_count != 0
    ):
        examples = (
            [str(item.get("series_id", "unknown")) for item in blockers[:8]]
            if isinstance(blockers, list)
            else []
        )
        detail = ", ".join(examples)
        suffix = f" Examples: {detail}" if detail else ""
        print(
            "::error::Public deployment blocked: the source-rights registry has not cleared "
            f"all included series ({blocked_count!r} blocked).{suffix}",
            file=sys.stderr,
        )
        return 1

    print(
        "Publication rights check passed for registry "
        f"{payload['registry_version']} and {payload.get('series_count', 'unknown')} series."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
