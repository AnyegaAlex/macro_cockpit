from __future__ import annotations

import pytest

from app.core.research_database_guard import validate_research_database_target


def test_research_target_requires_exact_pinned_remote_identity() -> None:
    assert validate_research_database_target(
        "postgresql+asyncpg://worker_rw:secret@research-branch.example.net/cockpit_research?sslmode=require",
        "research-branch.example.net",
        "cockpit_research",
    ) == ("research-branch.example.net", "cockpit_research", "worker_rw")


@pytest.mark.parametrize(
    ("url", "host", "database", "message"),
    [
        ("", "research.example.net", "cockpit_research", "RESEARCH_DATABASE_URL"),
        (
            "postgresql://worker_rw:p@research.example.net/cockpit_research?sslmode=require",
            "",
            "cockpit_research",
            "RESEARCH_DATABASE_HOST",
        ),
        (
            "postgresql://worker_rw:p@production.example.net/cockpit_research?sslmode=require",
            "research.example.net",
            "cockpit_research",
            "host does not match",
        ),
        (
            "postgresql://worker_rw:p@research.example.net/production?sslmode=require",
            "research.example.net",
            "production",
            "must end",
        ),
        (
            "postgresql://worker_rw:p@research.example.net/other_research?sslmode=require",
            "research.example.net",
            "cockpit_research",
            "database does not match",
        ),
        (
            "postgresql://api_rw:p@research.example.net/cockpit_research?sslmode=require",
            "research.example.net",
            "cockpit_research",
            "worker_rw",
        ),
        (
            "postgresql://worker_rw:p@localhost/cockpit_research?sslmode=require",
            "localhost",
            "cockpit_research",
            "remote database hostname",
        ),
        (
            "postgresql://worker_rw:p@research.example.net/cockpit_research",
            "research.example.net",
            "cockpit_research",
            "must require TLS",
        ),
    ],
)
def test_research_target_rejects_unpinned_or_unsafe_identity(
    url: str, host: str, database: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        validate_research_database_target(url, host, database)
