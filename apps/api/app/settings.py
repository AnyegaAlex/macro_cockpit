"""API settings, read from environment variables."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment configuration for the API."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    database_url: str = ""
    api_database_url: str | None = Field(default=None, validation_alias="API_DATABASE_URL")
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    sentry_dsn: str | None = None
    release: str | None = None
    max_observation_rows: int = Field(default=50_000, gt=0)
    statement_timeout_seconds: int = Field(default=30, gt=0)

    @model_validator(mode="after")
    def resolve_database_url(self) -> Settings:
        if self.api_database_url:
            self.database_url = self.api_database_url
        if not self.database_url:
            raise ValueError("API_DATABASE_URL or DATABASE_URL is required")
        return self
