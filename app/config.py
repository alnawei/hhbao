"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized runtime settings without hardcoded secrets or group rules."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = Field(default="TG Hongbao 2.0")
    app_env: Literal["development", "testing", "staging", "production"] = Field(
        default="development"
    )
    app_host: str = Field(default="0.0.0.0")
    app_port: int = Field(default=8000, ge=1, le=65535)
    default_timezone: str = Field(default="UTC")

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO"
    )
    log_format: Literal["json", "console"] = Field(default="json")

    database_url: str = Field(
        default="postgresql+asyncpg://hhbao:hhbao_dev_password@localhost:5432/hhbao"
    )
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=20, ge=0, le=200)
    db_echo: bool = Field(default=False)

    redis_url: str = Field(default="redis://localhost:6379/0")

    token_encryption_key: str = Field(default="")
    api_secret_key: str = Field(default="")

    bot_run_mode: Literal["polling", "webhook"] = Field(default="polling")
    webhook_base_url: str = Field(default="")
    bot_autostart: bool = Field(default=False)

    task_worker_enabled: bool = Field(default=False)
    task_poll_interval_seconds: float = Field(default=2.0, ge=0.5, le=60.0)

    @field_validator("default_timezone")
    @classmethod
    def require_utc_timezone(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized != "UTC":
            raise ValueError("default_timezone must be UTC per DATABASE.md")
        return "UTC"

    @model_validator(mode="after")
    def validate_production_guards(self) -> "Settings":
        if self.app_env != "production":
            return self

        api_key = self.api_secret_key.strip()
        if not api_key or "CHANGE_ME" in api_key.upper() or len(api_key) < 16:
            raise ValueError(
                "production requires api_secret_key to be non-placeholder and at least 16 characters"
            )

        enc_key = self.token_encryption_key.strip()
        if not enc_key or "CHANGE_ME" in enc_key.upper():
            raise ValueError(
                "production requires a real Fernet token_encryption_key"
            )
        from app.core.security import TokenCipher

        TokenCipher(enc_key)

        if self.bot_run_mode == "webhook":
            webhook_url = self.webhook_base_url.strip()
            if not webhook_url.startswith("https://"):
                raise ValueError(
                    "production webhook mode requires webhook_base_url starting with https://"
                )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
