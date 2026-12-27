"""Pydantic schemas for unified users, freeze/unfreeze actions, and read-only histories."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import (
    ClaimStatus,
    NextRoundStatus,
    PacketStatus,
    PacketType,
    RoundStatus,
    UserStatus,
)


class UserIdentifyRequest(BaseModel):
    """Auto-identify/upsert payload from any Bot role."""

    telegram_user_id: int = Field(gt=0)
    username: str | None = Field(default=None, max_length=255)
    first_name: str | None = Field(default=None, max_length=255)
    last_name: str | None = Field(default=None, max_length=255)
    avatar_file_id: str | None = Field(default=None, max_length=255)
    bot_id: int | None = Field(default=None, gt=0)
    group_id: int | None = Field(default=None, gt=0)
    action_name: str | None = Field(default=None, max_length=100)


class UserFreezeRequest(BaseModel):
    """Freeze request; non-blank reason validated by UserService."""

    reason: str = Field(default="", max_length=500)


class UserUnfreezeRequest(BaseModel):
    """Unfreeze request with optional admin note."""

    reason: str | None = Field(default=None, max_length=500)


class PointAccountSummary(BaseModel):
    """Unified point account summary (all values strictly DECIMAL(18,2))."""

    model_config = ConfigDict(from_attributes=True)

    available_balance: Decimal
    frozen_balance: Decimal
    total_balance: Decimal
    total_earned: Decimal
    total_spent: Decimal
    updated_at: datetime


class UserInvitationSummary(BaseModel):
    """Read-only invitation attribution for the user's own profile (no other user IDs)."""

    group_id: int
    group_name: str
    staff_id: int
    bot_id: int
    invite_code: str
    attributed_at: datetime


class UserDetailResponse(BaseModel):
    """User profile combined with unified point account and optional attribution."""

    id: int
    telegram_user_id: int
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    avatar_file_id: str | None = None
    status: UserStatus
    frozen_reason: str | None = None
    frozen_at: datetime | None = None
    frozen_by: int | None = None
    created_at: datetime
    updated_at: datetime
    last_active_at: datetime
    points: PointAccountSummary
    invitation: UserInvitationSummary | None = None


class UserIdentifyResponse(BaseModel):
    """Result of cross-Bot user identification/upsert."""

    created: bool
    user: UserDetailResponse


class UserListResponse(BaseModel):
    """Paginated user list for Management Bot and internal API."""

    items: list[UserDetailResponse]
    total: int
    page: int
    page_size: int


class UserStatsResponse(BaseModel):
    """Platform-wide user and point balance summary."""

    total_users: int
    active_users: int
    frozen_users: int
    disabled_users: int
    total_available_points: Decimal
    total_frozen_points: Decimal


class UserSentPacketItem(BaseModel):
    """Summary of a red packet created by the user."""

    packet_id: int
    packet_no: str
    group_id: int
    group_name: str
    packet_type: PacketType
    total_points: Decimal
    claimed_points: Decimal
    remaining_points: Decimal
    total_count: int
    claimed_count: int
    status: PacketStatus
    created_at: datetime


class UserClaimedPacketItem(BaseModel):
    """Summary of a red packet claim made by the user."""

    claim_id: int
    packet_id: int
    packet_no: str
    group_id: int
    group_name: str
    claim_points: Decimal
    claim_status: ClaimStatus
    claimed_at: datetime
    released_at: datetime | None = None


class UserPacketsResponse(BaseModel):
    """Paginated sent and/or claimed red packet history."""

    direction: str
    sent_items: list[UserSentPacketItem]
    sent_total: int
    claimed_items: list[UserClaimedPacketItem]
    claimed_total: int
    page: int
    page_size: int


class UserRoundRecordItem(BaseModel):
    """Read-only gift round participation record with masked best claimant display."""

    round_id: int
    round_no: str
    group_id: int
    group_name: str
    claim_points: Decimal
    round_status: RoundStatus
    next_round_status: NextRoundStatus
    best_user_display: str | None = None
    best_claim_points: Decimal | None = None
    is_chain_success: bool
    next_round_id: int | None = None
    claimed_at: datetime


class UserRoundsResponse(BaseModel):
    """Paginated gift round records."""

    items: list[UserRoundRecordItem]
    total: int
    page: int
    page_size: int
