"""Sentry initialisation shared by the services."""

from __future__ import annotations

import sentry_sdk


def init_sentry(
    *,
    dsn: str | None,
    environment: str,
    service: str,
    release: str | None,
) -> bool:
    """Initialise Sentry. Returns True when the SDK was enabled.

    In production a missing DSN is a configuration error and raises.
    """
    if not dsn:
        if environment == "production":
            raise RuntimeError("SENTRY_DSN is required when ENVIRONMENT=production")
        return False
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=release,
        # Preserve the former send_default_pii=False posture. Sentry 3.x uses
        # granular categories, whose defaults otherwise collect more data.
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
    sentry_sdk.set_tag("service", service)
    return True
