"""Async SQLAlchemy engine construction for Neon.

Neon exposes two hostnames per endpoint: a direct one and a pooled one
(the host contains "-pooler", PgBouncer in transaction mode). Runtime services
use the pooled host. Migrations, pg_dump, and role management need the direct host.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

_VALID_SSL_MODES = frozenset({"disable", "allow", "prefer", "require", "verify-ca", "verify-full"})
_UNSUPPORTED_QUERY_KEYS = ("channel_binding",)


@dataclass(frozen=True, slots=True)
class EngineSpec:
    """Connection settings derived from a libpq style URL."""

    url: URL
    connect_args: dict[str, object]
    pooled: bool


def _unique_statement_name() -> str:
    """Prepared statement names must be unique per statement behind PgBouncer."""
    return f"__asyncpg_{uuid.uuid4().hex}__"


def is_pooled_host(host: str | None) -> bool:
    """Return True when the host is a Neon pooled endpoint."""
    return host is not None and "-pooler" in host


def build_engine_spec(raw_url: str) -> EngineSpec:
    """Convert a libpq style Postgres URL into asyncpg settings.

    asyncpg rejects the libpq keys "sslmode" and "channel_binding", so they are
    removed from the URL. The sslmode value is passed to asyncpg as "ssl".
    """
    url = make_url(raw_url)
    if url.get_backend_name() != "postgresql":
        raise ValueError(f"Expected a postgresql URL, got backend {url.get_backend_name()!r}")

    query: dict[str, str | tuple[str, ...]] = dict(url.query)
    connect_args: dict[str, object] = {}

    sslmode = query.pop("sslmode", None)
    if sslmode is not None:
        if not isinstance(sslmode, str) or sslmode not in _VALID_SSL_MODES:
            raise ValueError(f"Unsupported sslmode {sslmode!r}")
        connect_args["ssl"] = sslmode
    for key in _UNSUPPORTED_QUERY_KEYS:
        query.pop(key, None)

    pooled = is_pooled_host(url.host)
    if pooled:
        query["prepared_statement_cache_size"] = "0"
        connect_args["statement_cache_size"] = 0
        connect_args["prepared_statement_name_func"] = _unique_statement_name

    async_url = url.set(drivername="postgresql+asyncpg", query=query)
    return EngineSpec(url=async_url, connect_args=connect_args, pooled=pooled)


def create_engine(
    raw_url: str,
    *,
    pool_size: int = 5,
    max_overflow: int = 0,
    use_null_pool: bool = False,
) -> AsyncEngine:
    """Create an async engine. Use use_null_pool for short lived processes."""
    spec = build_engine_spec(raw_url)
    if use_null_pool:
        return create_async_engine(
            spec.url,
            connect_args=spec.connect_args,
            poolclass=NullPool,
        )
    return create_async_engine(
        spec.url,
        connect_args=spec.connect_args,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=True,
        pool_recycle=300,
    )
