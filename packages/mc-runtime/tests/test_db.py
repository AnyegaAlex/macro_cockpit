from __future__ import annotations

import pytest
from mc_runtime.db import build_engine_spec, is_pooled_host


def test_direct_url_is_converted_to_asyncpg_with_ssl() -> None:
    spec = build_engine_spec(
        "postgresql://u:p@ep-a.eu-central-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    )
    assert spec.url.drivername == "postgresql+asyncpg"
    assert "sslmode" not in spec.url.query
    assert "channel_binding" not in spec.url.query
    assert spec.connect_args == {"ssl": "require"}
    assert spec.pooled is False


def test_pooled_url_disables_prepared_statement_cache() -> None:
    spec = build_engine_spec(
        "postgresql://u:p@ep-a-pooler.eu-central-1.aws.neon.tech/neondb?sslmode=require"
    )
    assert spec.pooled is True
    assert spec.url.query["prepared_statement_cache_size"] == "0"
    assert spec.connect_args["statement_cache_size"] == 0
    name_func = spec.connect_args["prepared_statement_name_func"]
    assert callable(name_func)
    assert name_func() != name_func()


def test_url_without_sslmode_has_no_ssl_argument() -> None:
    spec = build_engine_spec("postgresql://u:p@localhost:5432/cockpit_test")
    assert spec.connect_args == {}


def test_rejects_unknown_sslmode() -> None:
    with pytest.raises(ValueError, match="sslmode"):
        build_engine_spec("postgresql://u:p@localhost/db?sslmode=bogus")


def test_rejects_non_postgres_url() -> None:
    with pytest.raises(ValueError, match="postgresql"):
        build_engine_spec("mysql://u:p@localhost/db")


def test_is_pooled_host() -> None:
    assert is_pooled_host("ep-x-pooler.neon.tech")
    assert not is_pooled_host("ep-x.neon.tech")
    assert not is_pooled_host(None)
