"""Pydantic schemas for Telegram Bot management (never exposes tokens or secrets)."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.enums import BotRuntimeStatus, BotStatus, BotType


class BotRegisterRequest(BaseModel):
    """Register and optionally start a Telegram Bot."""

    bot_type: BotType
    token: str = Field(min_length=1, max_length=512)
    auto_start: bool = Field(default=True)

    @field_validator("token")
    @classmethod
    def strip_and_require_token(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Bot token must not be blank")
        return cleaned


class BotUpdateRequest(BaseModel):
    """Update Bot metadata, rotate token, or change active/inactive status."""

    bot_name: str | None = Field(default=None, min_length=1, max_length=255)
    status: BotStatus | None = Field(default=None)
    token: str | None = Field(default=None, min_length=1, max_length=512)

    @field_validator("bot_name")
    @classmethod
    def strip_bot_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("bot_name must not be blank")
        return cleaned

    @field_validator("token")
    @classmethod
    def strip_token(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("token must not be blank")
        return cleaned


class BotResponse(BaseModel):
    """Public Bot representation omitting encrypted_token and webhook_secret."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    telegram_bot_id: int
    bot_name: str
    bot_username: str
    bot_type: BotType
    status: BotStatus
    runtime_status: BotRuntimeStatus
    last_heartbeat_at: datetime | None = None
    last_error: str | None = None
    bound_group_id: int | None = None
    bound_group_name: str | None = None
    created_at: datetime
    updated_at: datetime


class BotRuntimeStatusResponse(BaseModel):
    """Live runtime snapshot combining DB record and BotManager registry state."""

    bot_id: int
    telegram_bot_id: int
    bot_type: BotType
    bot_username: str
    status: BotStatus
    runtime_status: BotRuntimeStatus
    run_mode: str
    is_registered: bool
    last_heartbeat_at: datetime | None = None
    last_error: str | None = None
