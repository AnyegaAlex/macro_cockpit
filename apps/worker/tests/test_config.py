from app.core.config import WorkerSettings


def test_worker_database_url_prefers_service_specific_value() -> None:
    settings = WorkerSettings(
        _env_file=None,
        WORKER_DATABASE_URL="postgresql://worker-role@db.example/cockpit_research",
        DATABASE_URL="postgresql://legacy-role@db.example/cockpit_research",
    )

    assert settings.database_url == "postgresql://worker-role@db.example/cockpit_research"


def test_worker_database_url_keeps_legacy_fallback() -> None:
    settings = WorkerSettings(
        _env_file=None,
        DATABASE_URL="postgresql://legacy-role@db.example/cockpit_research",
    )

    assert settings.database_url == "postgresql://legacy-role@db.example/cockpit_research"
