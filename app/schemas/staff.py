"""Pydantic schemas for staff lifecycle, bot assignments, gift fund ledger, statistics, and reward reviews."""

from datetime import date, datetime
from decimal import Decimal
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StrictStr, model_validator

from app.models.enums import (
    AssignmentRole,
    AssignmentStatus,
    RewardReviewStatus,
    StaffFundRecordType,
    StaffStatus,
)


class StaffFundAccountSummary(BaseModel):
    """Independent staff gift fund account summary."""

    fund_account_id: int
    staff_id: int
    available_balance: Decimal
    frozen_balance: Decimal
    total_balance: Decimal
    updated_at: datetime


class StaffFundRecordItem(BaseModel):
    """Append-only staff gift fund ledger entry."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    record_no: str
    idempotency_key: str
    fund_account_id: int
    staff_id: int
    operator_id: int | None = None
    record_type: StaffFundRecordType
    amount: Decimal
    available_before: Decimal
    available_after: Decimal
    frozen_before: Decimal
    frozen_after: Decimal
    reference_type: str | None = None
    reference_id: int | None = None
    reason: str | None = None
    created_at: datetime


class StaffFundRecordListResponse(BaseModel):
    """Paginated staff gift fund ledger records."""

    items: list[StaffFundRecordItem]
    total: int
    page: int
    page_size: int


class StaffFundMutationRequest(BaseModel):
    """Administrator allocate or reclaim request for staff gift funds."""

    amount: StrictInt | StrictFloat | Decimal | StrictStr
    reason: str = Field(min_length=1, max_length=500)


class StaffFundMutationResponse(BaseModel):
    """Result of an idempotent staff gift fund mutation."""

    record: StaffFundRecordItem
    account: StaffFundAccountSummary
    is_duplicate: bool = False


class StaffCreateRequest(BaseModel):
    """Create/reactivate a staff member linked to an existing platform User."""

    user_id: int | None = Field(default=None, gt=0)
    telegram_user_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        if (self.user_id is None) == (self.telegram_user_id is None):
            raise ValueError("Provide exactly one of user_id or telegram_user_id")
        return self


class StaffStatusUpdateRequest(BaseModel):
    """Activate or deactivate a staff member without deleting history."""

    staff_status: StaffStatus


class BotAssignmentItem(BaseModel):
    """Staff assignment to a group interaction Bot."""

    assignment_id: int
    bot_id: int
    bot_username: str
    group_id: int | None = None
    group_name: str | None = None
    staff_id: int
    staff_user_id: int
    staff_display_name: str
    assignment_role: AssignmentRole
    status: AssignmentStatus
    created_at: datetime


class BotAssignmentCreateRequest(BaseModel):
    """Assign a staff member as PRIMARY or ASSISTANT on a group interaction Bot."""

    bot_id: int = Field(gt=0)
    staff_id: int = Field(gt=0)
    assignment_role: AssignmentRole


class StaffDetailResponse(BaseModel):
    """Full staff member profile with gift fund balance and active bot assignments."""

    id: int
    user_id: int
    telegram_user_id: int
    username: str | None = None
    first_name: str | None = None
    staff_status: StaffStatus
    fund_account: StaffFundAccountSummary
    assignments: list[BotAssignmentItem]
    created_at: datetime
    updated_at: datetime


class StaffListResponse(BaseModel):
    """Paginated staff directory."""

    items: list[StaffDetailResponse]
    total: int
    page: int
    page_size: int


class BotStaffOverviewResponse(BaseModel):
    """Bot staff overview showing 1 primary and up to max_assistants_per_bot assistants."""

    bot_id: int
    bot_username: str
    group_id: int | None = None
    group_name: str | None = None
    max_assistants_per_bot: int
    primary_staff: BotAssignmentItem | None = None
    assistants: list[BotAssignmentItem]


class StaffGroupStatisticsItem(BaseModel):
    """Non-gambling operational statistics for one authorized (bot, group) scope."""

    staff_id: int
    bot_id: int
    bot_username: str
    group_id: int
    group_name: str
    invite_visits_count: int
    new_users_count: int
    interaction_active_users_count: int
    service_active_users_count: int
    active_users_count: int
    packets_count: int
    packet_participants_count: int
    total_packet_points: Decimal


class StaffStatisticsResponse(BaseModel):
    """Aggregated performance statistics strictly scoped to authorized groups."""

    staff_id: int
    staff_user_id: int
    start_date: date | None = None
    end_date: date | None = None
    total_invite_visits: int
    total_new_users: int
    total_interaction_active_users: int
    total_service_active_users: int
    total_active_users: int
    total_packets: int
    total_packet_participants: int
    total_packet_points: Decimal
    groups: list[StaffGroupStatisticsItem]


class StaffRewardReviewCreateRequest(BaseModel):
    """Create a manual pending staff performance reward review (zero auto-commission)."""

    staff_id: int = Field(gt=0)
    period_start: date
    period_end: date
    reward_points: StrictInt | StrictFloat | Decimal | StrictStr = Decimal("0.00")
    review_note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def validate_period(self) -> Self:
        if self.period_end < self.period_start:
            raise ValueError("period_end must be greater than or equal to period_start")
        return self


class StaffRewardReviewDecisionRequest(BaseModel):
    """Approve or reject a pending manual staff reward review (no automatic payout)."""

    review_status: RewardReviewStatus
    review_note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def validate_decision(self) -> Self:
        if self.review_status not in {RewardReviewStatus.APPROVED, RewardReviewStatus.REJECTED}:
            raise ValueError("review_status must be APPROVED or REJECTED")
        return self


class StaffRewardReviewResponse(BaseModel):
    """Manual staff performance reward review record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    staff_id: int
    period_start: date
    period_end: date
    reward_points: Decimal
    review_status: RewardReviewStatus
    reviewer_id: int | None = None
    review_note: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime


class StaffRewardReviewListResponse(BaseModel):
    """Paginated staff reward review records."""

    items: list[StaffRewardReviewResponse]
    total: int
    page: int
    page_size: int


class MaxAssistantsSettingRequest(BaseModel):
    """Update platform default max_assistants_per_bot in system_settings."""

    max_assistants_per_bot: int = Field(ge=0, le=50)


class MaxAssistantsSettingResponse(BaseModel):
    """Current platform max_assistants_per_bot setting."""

    setting_key: str = "max_assistants_per_bot"
    max_assistants_per_bot: int
    updated_by: int | None = None
    updated_at: datetime | None = None
