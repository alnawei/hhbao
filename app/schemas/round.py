"""Pydantic schemas for gift rounds, best claimant results, 18 events, and next-round offers."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StrictStr

from app.models.enums import (
    FundingSourceType,
    LockTriggerType,
    NextRoundOfferChannel,
    NextRoundStatus,
    RoundEventType,
    RoundStatus,
)
from app.schemas.packet import PacketDetailResponse


class RoundBestCandidateResponse(BaseModel):
    """Best claimant candidate or locked result (zero raw other-user Telegram ID)."""

    round_id: int
    round_no: str
    round_status: RoundStatus
    candidate_state: str  # "BEST_LOCKED" | "BEST_CANDIDATE" | "NONE"
    best_user_public_display: str | None = None
    best_claim_points: Decimal | None = None
    best_claim_id: int | None = None
    claimed_at: datetime | None = None
    display_text: str


class RoundDetailResponse(BaseModel):
    """Gift round detail separating round_status (8) and next_round_status (6)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    round_no: str
    packet_id: int
    packet_no: str
    group_id: int
    group_name: str
    staff_id: int
    funding_source_type: FundingSourceType
    funding_source_id: int
    total_amount: Decimal
    total_count: int
    claimed_count: int
    claimed_points: Decimal
    remaining_points: Decimal
    round_status: RoundStatus
    next_round_status: NextRoundStatus
    next_round_offer_expires_at: datetime | None = None
    next_round_offer_channel: NextRoundOfferChannel | None = None
    next_round_offer_message_id: int | None = None
    lock_trigger_type: LockTriggerType | None = None
    locked_by_user_id: int | None = None
    parent_round_id: int | None = None
    next_round_id: int | None = None
    best_user_id: int | None = None
    best_claim_id: int | None = None
    best_claim_points: Decimal | None = None
    best_display_text: str | None = None
    started_at: datetime | None = None
    expires_at: datetime
    locked_at: datetime | None = None
    ended_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    is_duplicate: bool = False


class RoundListResponse(BaseModel):
    """Paginated gift round listing."""

    items: list[RoundDetailResponse]
    total: int
    page: int
    page_size: int


class RoundEventItem(BaseModel):
    """Append-only gift round event entry."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    round_id: int
    event_type: RoundEventType
    event_data: dict[str, Any]
    point_transaction_id: int | None = None
    staff_fund_record_id: int | None = None
    idempotency_key: str
    created_at: datetime


class RoundEventListResponse(BaseModel):
    """Paginated append-only gift round event history."""

    items: list[RoundEventItem]
    total: int
    page: int
    page_size: int


class NextRoundConfirmRequest(BaseModel):
    """Voluntary best-claimant confirmation request (total_amount fixed equal to parent)."""

    total_amount: StrictInt | StrictFloat | Decimal | StrictStr | None = None
    total_count: int | None = Field(default=None, ge=1)
    expire_minutes: int | None = None
    auto_publish: bool = True


class NextRoundConfirmResponse(BaseModel):
    """Result of confirming and creating the independent next gift round."""

    parent_round: RoundDetailResponse
    next_round: RoundDetailResponse
    packet: PacketDetailResponse
    is_duplicate: bool = False


class NextRoundDeclineResponse(BaseModel):
    """Result of declining or timing out a next-round offer."""

    round_id: int
    round_status: RoundStatus
    next_round_status: NextRoundStatus
    is_timeout: bool = False
    is_duplicate: bool = False


class RoundExpireResponse(BaseModel):
    """Result of expiring and rolling back a gift round."""

    round_id: int
    round_status: RoundStatus
    next_round_status: NextRoundStatus
    refunded_claims_count: int
    refunded_claims_points: Decimal
    unclaimed_returned_points: Decimal
    is_duplicate: bool = False
