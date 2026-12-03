from app.settings import Settings


def test_api_database_url_prefers_service_specific_value() -> None:
    settings = Settings(
        _env_file=None,
        API_DATABASE_URL="postgresql://api-role@db.example/cockpit_research",
        DATABASE_URL="postgresql://legacy-role@db.example/cockpit_research",
    )

    assert settings.database_url == "postgresql://api-role@db.example/cockpit_research"


def test_api_database_url_keeps_legacy_fallback() -> None:
    settings = Settings(
        _env_file=None,
        DATABASE_URL="postgresql://legacy-role@db.example/cockpit_research",
    )

    assert settings.database_url == "postgresql://legacy-role@db.example/cockpit_research"
