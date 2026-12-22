"""
Application settings, loaded from environment variables (and an optional .env file).

Every setting has a safe default so the app boots locally with zero configuration.
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent          # jicho/app
PROJECT_DIR = BASE_DIR.parent                       # jicho/
DATA_DIR = PROJECT_DIR / "data"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # ── Runtime ────────────────────────────────────────────────────────────
    environment: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"
    log_json: bool = False

    # ── Database ───────────────────────────────────────────────────────────
    # SQLite for a single instance; set a Postgres URL to run several web instances.
    database_url: str = f"sqlite:///{PROJECT_DIR / 'jicho.db'}"

    # ── Security ───────────────────────────────────────────────────────────
    admin_secret: str = ""
    cors_origins: list[str] = Field(default_factory=list)

    # ── Scheduler ──────────────────────────────────────────────────────────
    # Set to false on web instances when a dedicated worker (python -m app.worker) runs the jobs.
    run_scheduler: bool = True
    pipeline_cron_hour: int = 2
    pipeline_cron_minute: int = 0
    timezone: str = "Africa/Nairobi"
    run_pipeline_on_empty_db: bool = True
    pipeline_lock_ttl_minutes: int = 120

    # ── Scrapers ───────────────────────────────────────────────────────────
    scraper_timeout_seconds: float = 30.0
    scraper_max_items_per_source: int = 30
    scraper_user_agent: str = (
        "Mozilla/5.0 (compatible; JichoWananchi/2.0; civic-tracker)"
    )
    # Hosts whose TLS chain is known to be broken upstream. Verification is skipped
    # ONLY for these hosts, and each such request is logged as a warning. Empty by default:
    # every current source serves a valid certificate.
    scraper_insecure_hosts: list[str] = Field(default_factory=list)
    gazette_source_url: str = "https://new.kenyalaw.org/gazettes/"

    # ── AI summariser ──────────────────────────────────────────────────────
    anthropic_api_key: str = ""
    summariser_model: str = "claude-opus-5-5"
    summariser_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    summariser_max_tokens: int = 16000
    summariser_concurrency: int = 4
    summariser_max_attempts: int = 3
    summariser_max_input_chars: int = 200_000
    summariser_use_fallbacks: bool = True
    # Official bill PDFs are sent to Claude (via the Files API) when a bill has no text;
    # Parliament's PDFs are scans, which Claude reads page by page. Larger files are skipped.
    summariser_max_pdf_mb: float = 100.0
    # Sites whose content must not be sent to an AI model (robots.txt `ai-input=no`).
    # Items whose text or document comes from these hosts are never summarised.
    ai_input_blocked_hosts: list[str] = Field(
        default_factory=lambda: ["kenyalaw.org", "www.kenyalaw.org", "new.kenyalaw.org"]
    )

    # ── Civic data ─────────────────────────────────────────────────────────
    election_date: date = date(2027, 8, 10)
    api_cache_seconds: int = 60

    @field_validator("database_url")
    @classmethod
    def _normalise_db_url(cls, v: str) -> str:
        # Render/Heroku hand out postgres:// URLs; SQLAlchemy needs an explicit driver.
        if v.startswith("postgres://"):
            v = "postgresql://" + v[len("postgres://"):]
        if v.startswith("postgresql://"):
            v = "postgresql+psycopg://" + v[len("postgresql://"):]
        return v

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def summariser_enabled(self) -> bool:
        return bool(self.anthropic_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
