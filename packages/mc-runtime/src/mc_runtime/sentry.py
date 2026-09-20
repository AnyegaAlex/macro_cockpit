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
        send_default_pii=False,
        traces_sample_rate=0.0,
    )
    sentry_sdk.set_tag("service", service)
    return True
