"""Fail-closed validation for the GitHub Actions research database target."""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import os
from urllib.parse import parse_qs, unquote, urlsplit

from mc_runtime.db import create_engine
from sqlalchemy import text

_ALLOWED_SCHEMES = {
    "postgres",
    "postgresql",
    "postgresql+asyncpg",
    "postgresql+psycopg",
}
_REQUIRED_ROLE = "worker_rw"
_ALLOWED_DATABASE_SUFFIXES = ("_research", "_staging")


def validate_research_database_target(
    database_url: str,
    expected_host: str,
    expected_database: str,
) -> tuple[str, str, str]:
    """Validate URL identity against independently configured environment allowlists.

    The expected host and database must be environment-scoped GitHub variables.
    Only the URL itself is held in the environment secret. The host pin is intended
    to identify a dedicated database branch/endpoint, not merely a provider domain.
    """
    if not database_url:
        raise ValueError("RESEARCH_DATABASE_URL is required in the research environment.")
    if not expected_host or not expected_database:
        raise ValueError(
            "RESEARCH_DATABASE_HOST and RESEARCH_DATABASE_NAME must be configured "
            "as research-environment variables."
        )

    try:
        parsed = urlsplit(database_url)
        host = (parsed.hostname or "").rstrip(".").lower()
        database = unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1]).lower()
        username = unquote(parsed.username or "").lower()
    except ValueError:
        raise ValueError("RESEARCH_DATABASE_URL is malformed.") from None

    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise ValueError("RESEARCH_DATABASE_URL must be a PostgreSQL connection URL.")
    sslmode = parse_qs(parsed.query).get("sslmode", [""])[0].lower()
    if sslmode not in {"require", "verify-ca", "verify-full"}:
        raise ValueError("RESEARCH_DATABASE_URL must require TLS with sslmode=require or stronger.")
    if not host or "." not in host or host in {"localhost", "localhost.localdomain"}:
        raise ValueError("RESEARCH_DATABASE_URL must use the pinned remote database hostname.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError(
            "RESEARCH_DATABASE_URL must use the pinned DNS hostname, not an IP address."
        )

    pinned_host = expected_host.rstrip(".").lower()
    pinned_database = expected_database.lower()
    if host != pinned_host:
        raise ValueError("RESEARCH_DATABASE_URL host does not match RESEARCH_DATABASE_HOST.")
    if not pinned_database.endswith(_ALLOWED_DATABASE_SUFFIXES):
        raise ValueError("RESEARCH_DATABASE_NAME must end in '_research' or '_staging'.")
    if database != pinned_database:
        raise ValueError("RESEARCH_DATABASE_URL database does not match RESEARCH_DATABASE_NAME.")
    if username != _REQUIRED_ROLE:
        raise ValueError("RESEARCH_DATABASE_URL must use the restricted worker_rw role.")

    return host, database, username


async def verify_live_database_identity(
    database_url: str, expected_database: str, *, require_ssl: bool = True
) -> None:
    """Connect and verify database, effective role, and (by default) TLS."""
    engine = create_engine(database_url, use_null_pool=True)
    try:
        async with engine.connect() as connection:
            row = (
                (
                    await connection.execute(
                        text(
                            "SELECT current_database() AS database_name, current_user AS role_name"
                        )
                    )
                )
                .mappings()
                .one()
            )
            if str(row["database_name"]).lower() != expected_database.lower():
                raise ValueError("Connected PostgreSQL database does not match the pinned name.")
            if str(row["role_name"]).lower() != _REQUIRED_ROLE:
                raise ValueError("Connected PostgreSQL role is not worker_rw.")
            if require_ssl:
                sslmode = parse_qs(urlsplit(database_url).query).get("sslmode", [""])[0].lower()
                if sslmode not in {"require", "verify-ca", "verify-full"}:
                    raise ValueError("Research database URL does not require TLS/SSL.")
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    database_url = os.environ.get("WORKER_DATABASE_URL") or os.environ.get("DATABASE_URL", "")
    expected_host = os.environ.get("RESEARCH_DATABASE_HOST", "")
    expected_database = os.environ.get("RESEARCH_DATABASE_NAME", "")
    try:
        host, database, role = validate_research_database_target(
            database_url, expected_host, expected_database
        )
        asyncio.run(verify_live_database_identity(database_url, database))
    except Exception as exc:
        raise SystemExit(str(exc)) from None
    print(f"Research database identity verified: {database} on {host} as {role}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
