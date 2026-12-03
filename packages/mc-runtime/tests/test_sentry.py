from __future__ import annotations

from unittest.mock import Mock

import pytest
import sentry_sdk
from mc_runtime.sentry import init_sentry


def test_init_sentry_uses_explicit_privacy_preserving_data_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    init_mock = Mock()
    set_tag_mock = Mock()
    monkeypatch.setattr(sentry_sdk, "init", init_mock)
    monkeypatch.setattr(sentry_sdk, "set_tag", set_tag_mock)

    enabled = init_sentry(
        dsn="https://public@example.ingest.sentry.io/1",
        environment="test",
        service="api",
        release="test-release",
    )

    assert enabled is True
    init_mock.assert_called_once_with(
        dsn="https://public@example.ingest.sentry.io/1",
        environment="test",
        release="test-release",
        data_collection={
            "user_info": False,
            "http_bodies": [],
            "graphql": {"document": False, "variables": False},
            "gen_ai": {"inputs": False, "outputs": False},
            "mcp": {"inputs": False, "outputs": False},
            "database_query_data": False,
            "queues": False,
            "stack_frame_variables": {"mode": "denylist"},
            "http_headers": {
                "request": {
                    "mode": "denylist",
                    "terms": ["forwarded", "-ip", "remote-", "via", "-user"],
                },
            },
            "cookies": {
                "mode": "denylist",
                "terms": ["forwarded", "-ip", "remote-", "via", "-user"],
            },
            "url_query_params": {
                "mode": "denylist",
                "terms": ["forwarded", "-ip", "remote-", "via", "-user"],
            },
        },
        traces_sample_rate=0.0,
    )
    set_tag_mock.assert_called_once_with("service", "api")


def test_init_sentry_is_disabled_without_dsn_outside_production() -> None:
    assert (
        init_sentry(
            dsn=None,
            environment="test",
            service="api",
            release=None,
        )
        is False
    )
