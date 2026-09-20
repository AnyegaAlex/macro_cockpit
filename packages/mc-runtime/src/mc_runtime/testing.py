"""Helpers for tests that need a migrated Postgres database."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy.engine import make_url


def require_test_database_url() -> str:
    """Return TEST_DATABASE_URL or raise. The database name must contain "test".

    The test fixtures downgrade the schema to base, which destroys all data.
    Set ALLOW_TEST_DB_RESET=1 to bypass the name check for a disposable Neon branch.
    """
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        raise RuntimeError("TEST_DATABASE_URL is not set. See .env.example.")
    database = make_url(url).database or ""
    if "test" not in database and os.environ.get("ALLOW_TEST_DB_RESET") != "1":
        raise RuntimeError(
            f"Refusing to reset database {database!r}: its name must contain 'test' "
            "or ALLOW_TEST_DB_RESET=1 must be set."
        )
    return url


def run_alembic(url: str, ini_path: Path, *args: str) -> None:
    """Run the alembic CLI against url. Raises on a non-zero exit code."""
    env = dict(os.environ)
    env["DATABASE_URL_DIRECT"] = url
    completed = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ini_path), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"alembic {' '.join(args)} failed with code {completed.returncode}\n"
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )


def reset_and_migrate(url: str, ini_path: Path) -> None:
    """Downgrade to base, then upgrade to head."""
    run_alembic(url, ini_path, "downgrade", "base")
    run_alembic(url, ini_path, "upgrade", "head")
