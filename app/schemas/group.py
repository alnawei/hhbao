"""Pydantic schemas for Telegram groups and group_bot_configs (business params only)."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.enums import GroupStatus


class GroupCreateRequest(BaseModel):
    """Create a Telegram group and optionally bind an active group interaction Bot."""

    telegram_chat_id: int
    group_name: str = Field(min_length=1, max_length=255)
    interaction_bot_id: int | None = Field(default=None, gt=0)

    @field_validator("group_name")
    @classmethod
    def strip_group_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("group_name must not be blank")
        return cleaned


class GroupBindBotRequest(BaseModel):
    """Bind a group interaction Bot to a group."""

    interaction_bot_id: int = Field(gt=0)


class GroupResponse(BaseModel):
    """Group summary including bound Bot and current config version."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    telegram_chat_id: int
    group_name: str
    interaction_bot_id: int | None = None
    interaction_bot_username: str | None = None
    status: GroupStatus
    config_version: int = 1
    created_at: datetime
    updated_at: datetime


class GroupConfigResponse(BaseModel):
    """Group business parameters and feature toggles (NO permission fields)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    group_id: int
    min_packet_amount: Decimal
    max_packet_amount: Decimal
    default_packet_count: int
    min_packet_count: int
    max_packet_count: int
    default_expire_minutes: int
    min_expire_minutes: int
    max_expire_minutes: int
    participation_balance_threshold: Decimal
    enable_normal_packet: bool
    enable_welfare_packet: bool
    enable_scheduled: bool
    enable_best_claimant: bool
    enable_gift_round: bool
    config_version: int
    updated_at: datetime


class GroupConfigUpdateRequest(BaseModel):
    """Partial update schema for group_bot_configs business parameters."""

    min_packet_amount: Decimal | None = Field(default=None, gt=Decimal("0"))
    max_packet_amount: Decimal | None = Field(default=None, gt=Decimal("0"))
    default_packet_count: int | None = Field(default=None, ge=1)
    min_packet_count: int | None = Field(default=None, ge=1)
    max_packet_count: int | None = Field(default=None, ge=1)
    default_expire_minutes: int | None = Field(default=None, ge=1, le=1440)
    min_expire_minutes: int | None = Field(default=None, ge=1, le=1440)
    max_expire_minutes: int | None = Field(default=None, ge=1, le=1440)
    participation_balance_threshold: Decimal | None = Field(default=None, ge=Decimal("0"))
    enable_normal_packet: bool | None = None
    enable_welfare_packet: bool | None = None
    enable_scheduled: bool | None = None
    enable_best_claimant: bool | None = None
    enable_gift_round: bool | None = None

    @field_validator(
        "min_packet_amount",
        "max_packet_amount",
        "participation_balance_threshold",
    )
    @classmethod
    def validate_two_decimals(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        exponent = value.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -2:
            raise ValueError("Point values support at most 2 decimal places")
        return value.quantize(Decimal("0.01"))
