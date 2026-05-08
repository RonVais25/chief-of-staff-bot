from __future__ import annotations

import pathlib
from typing import Optional
from pydantic import computed_field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve .env relative to the repo root (two levels above this file: src/assistant/config.py)
_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent
_ENV_FILE = _REPO_ROOT / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,  # empty shell vars don't override .env values
    )

    # ── Required ──────────────────────────────────────────────────────────────
    TELEGRAM_TOKEN: str
    ANTHROPIC_API_KEY: str
    ALLOWED_USER_IDS: str  # comma-separated ints, parsed below

    # ── Database ──────────────────────────────────────────────────────────────
    DATABASE_URL: str = "sqlite+aiosqlite:///./assistant.db"

    # ── Timezone ──────────────────────────────────────────────────────────────
    TIMEZONE: str = "UTC"

    # ── Google (optional, required when ENABLE_CALENDAR or ENABLE_GMAIL) ─────
    GOOGLE_CREDENTIALS_PATH: Optional[str] = None
    GOOGLE_TOKEN_PATH: Optional[str] = "token.json"

    # ── Feature flags ─────────────────────────────────────────────────────────
    ENABLE_GMAIL: bool = False
    ENABLE_CALENDAR: bool = True
    ENABLE_VOICE: bool = False
    ENABLE_APPLE_REMINDERS: bool = False
    ENABLE_WEB_SEARCH: bool = False
    ENABLE_BACKUPS: bool = False

    # ── Apple Reminders (optional) ────────────────────────────────────────────
    APPLE_ID: Optional[str] = None
    APPLE_APP_PASSWORD: Optional[str] = None
    DEFAULT_REMINDER_LIST: str = "Reminders"

    # ── Briefing / scheduler timings ──────────────────────────────────────────
    BRIEFING_TIME_MORNING: str = "07:00"
    BRIEFING_TIME_EVENING: str = "21:00"
    EMAIL_TRIAGE_INTERVAL_MINUTES: int = 60

    # ── Voice / Whisper ───────────────────────────────────────────────────────
    WHISPER_MODEL: str = "base.en"
    PIPER_VOICE: str = "en_US-lessac-medium"

    # ── Backups ───────────────────────────────────────────────────────────────
    BACKUP_S3_ENDPOINT: Optional[str] = None
    BACKUP_S3_BUCKET: Optional[str] = None
    BACKUP_S3_KEY: Optional[str] = None
    BACKUP_S3_SECRET: Optional[str] = None
    BACKUP_RETENTION_DAYS: int = 14
    BACKUP_TIME_LOCAL: str = "03:00"

    # ── Spend cap ─────────────────────────────────────────────────────────────
    DAILY_SPEND_CAP_USD: float = 1.00

    # ── Health check ──────────────────────────────────────────────────────────
    HEALTH_CHECK_PORT: int = 8080

    @field_validator("ALLOWED_USER_IDS")
    @classmethod
    def _parse_allowed(cls, v: str) -> str:
        for part in v.split(","):
            part = part.strip()
            if part:
                int(part)  # raises ValueError if not numeric
        return v

    @computed_field  # type: ignore[misc]
    @property
    def allowed_user_ids(self) -> list[int]:
        return [int(x.strip()) for x in self.ALLOWED_USER_IDS.split(",") if x.strip()]

    @model_validator(mode="after")
    def _check_google(self) -> "Settings":
        if (self.ENABLE_CALENDAR or self.ENABLE_GMAIL) and not self.GOOGLE_CREDENTIALS_PATH:
            import warnings
            warnings.warn(
                "ENABLE_CALENDAR or ENABLE_GMAIL is true but GOOGLE_CREDENTIALS_PATH is not set. "
                "Google features will be unavailable.",
                stacklevel=2,
            )
        return self

    @model_validator(mode="after")
    def _check_apple(self) -> "Settings":
        if self.ENABLE_APPLE_REMINDERS and (not self.APPLE_ID or not self.APPLE_APP_PASSWORD):
            import warnings
            warnings.warn(
                "ENABLE_APPLE_REMINDERS is true but APPLE_ID or APPLE_APP_PASSWORD is not set. "
                "Apple Reminders mirror will be unavailable.",
                stacklevel=2,
            )
        return self


settings = Settings()
