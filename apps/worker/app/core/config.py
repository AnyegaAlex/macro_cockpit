"""Worker settings, read from environment variables."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.sources.fred import DEFAULT_BASE_URL

_REPO_ROOT = Path(__file__).resolve().parents[4]
_DEFAULT_REGISTRY = _REPO_ROOT / "packages" / "series-registry" / "series.json"


class WorkerSettings(BaseSettings):
    """Environment configuration for the ingestion worker."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    database_url: str = ""
    worker_database_url: str | None = Field(default=None, validation_alias="WORKER_DATABASE_URL")
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    sentry_dsn: str | None = None
    release: str | None = None
    fred_api_key: str | None = None
    imf_sdmx_subscription_key: str | None = None
    macro_cache_dir: Path = _REPO_ROOT / ".macro_cache"
    site_output_dir: Path = _REPO_ROOT / "site"
    publish_raw_series: bool = False
    enable_yahoo: bool = True
    enable_bis: bool = True
    enable_imf: bool = False
    enable_cftc: bool = True
    enable_oecd: bool = True
    fred_base_url: str = DEFAULT_BASE_URL
    series_registry_path: Path = _DEFAULT_REGISTRY
    neon_storage_limit_bytes: int = Field(default=536_870_912, gt=0)
    research_archive_limit_bytes: int = Field(default=128 * 1024 * 1024, gt=0)

    @model_validator(mode="after")
    def resolve_database_url(self) -> WorkerSettings:
        if self.worker_database_url:
            self.database_url = self.worker_database_url
        if not self.database_url:
            raise ValueError("WORKER_DATABASE_URL or DATABASE_URL is required")
        return self
