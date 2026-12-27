"""Pydantic schemas for red packets, claims, cancellation, and expiration."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StrictStr

from app.models.enums import ClaimStatus, FundingSourceType, PacketStatus, PacketType


class PacketCreateRequest(BaseModel):
    """Create a normal or welfare red packet (immediate or scheduled)."""

    group_id: int = Field(gt=0)
    packet_type: PacketType = PacketType.NORMAL
    total_points: StrictInt | StrictFloat | Decimal | StrictStr
    total_count: int | None = Field(default=None, ge=1)
    expire_minutes: int | None = None
    scheduled_at: datetime | None = None
    auto_publish: bool = True


class PacketDetailResponse(BaseModel):
    """Red packet detail including immutable config snapshot and masked creator display."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    packet_no: str
    group_id: int
    group_name: str
    bot_id: int
    telegram_chat_id: int
    telegram_message_id: int | None = None
    creator_user_id: int
    creator_public_display: str
    packet_type: PacketType
    funding_source_type: FundingSourceType
    funding_source_id: int
    total_points: Decimal
    total_count: int
    claimed_points: Decimal
    claimed_count: int
    remaining_points: Decimal
    status: PacketStatus
    config_snapshot: dict[str, Any]
    scheduled_at: datetime | None = None
    retry_count: int
    max_retries: int
    failure_reason: str | None = None
    expires_at: datetime
    created_at: datetime
    updated_at: datetime
    is_duplicate: bool = False


class PacketListResponse(BaseModel):
    """Paginated red packet listing."""

    items: list[PacketDetailResponse]
    total: int
    page: int
    page_size: int


class PacketClaimResponse(BaseModel):
    """Result of claiming a single share from an active red packet."""

    claim_id: int
    packet_id: int
    packet_no: str
    user_id: int
    first_name_snapshot: str
    public_display: str
    claim_points: Decimal
    claim_status: ClaimStatus
    claimed_at: datetime
    released_at: datetime | None = None
    packet_status: PacketStatus
    claimed_count: int
    total_count: int
    remaining_points: Decimal
    is_duplicate: bool = False


class PacketClaimRecordItem(BaseModel):
    """Public claim record using masked Telegram ID + First Name snapshot (no raw ID)."""

    claim_id: int
    packet_id: int
    first_name_snapshot: str
    public_user_display: str
    display_text: str
    claim_points: Decimal
    claim_status: ClaimStatus
    claimed_at: datetime
    released_at: datetime | None = None


class PacketClaimListResponse(BaseModel):
    """Paginated public claim records for a red packet."""

    items: list[PacketClaimRecordItem]
    total: int
    page: int
    page_size: int


class PacketCancelResponse(BaseModel):
    """Result of cancelling a scheduled red packet."""

    packet_id: int
    status: PacketStatus
    refunded_points: Decimal
    is_duplicate: bool = False


class PacketExpireResponse(BaseModel):
    """Result of expiring an active non-round red packet."""

    packet_id: int
    status: PacketStatus
    refunded_points: Decimal
    is_duplicate: bool = False
