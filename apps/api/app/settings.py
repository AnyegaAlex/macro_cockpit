"""API settings, read from environment variables."""

from __future__ import annotations

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment configuration for the API."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    sentry_dsn: str | None = None
    release: str | None = None
    max_observation_rows: int = Field(default=50_000, gt=0)
    statement_timeout_seconds: int = Field(default=30, gt=0)
