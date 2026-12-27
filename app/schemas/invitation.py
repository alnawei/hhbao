"""Pydantic schemas for invitation links, visits, immutable attributions, and statistics."""

from datetime import date, datetime

from pydantic import BaseModel, Field

from app.models.enums import InviteLinkStatus


class InvitationLinkCreateRequest(BaseModel):
    """Create or retrieve the primary active invitation link for (staff, bot, group)."""

    staff_id: int = Field(gt=0)
    bot_id: int = Field(gt=0)
    group_id: int = Field(gt=0)


class InvitationLinkResponse(BaseModel):
    """Invitation link metadata with separated visit and effective attribution counts."""

    id: int
    staff_id: int
    staff_user_id: int
    bot_id: int
    bot_username: str
    group_id: int
    group_name: str
    invite_code: str
    deep_link_url: str
    status: InviteLinkStatus
    visits_count: int
    attributions_count: int
    created_at: datetime


class InvitationLinkListResponse(BaseModel):
    """Paginated invitation link listing."""

    items: list[InvitationLinkResponse]
    total: int
    page: int
    page_size: int


class InvitationVisitRequest(BaseModel):
    """Record a visit event via an invite deep-link code."""

    invite_code: str = Field(min_length=1, max_length=100)
    telegram_user_id: int = Field(gt=0)
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    bot_id: int | None = Field(default=None, gt=0)


class InvitationVisitResponse(BaseModel):
    """Outcome of recording a visit and optional immutable first-touch attribution."""

    visit_id: int
    invite_link_id: int
    staff_id: int
    bot_id: int
    group_id: int
    group_name: str
    user_id: int
    is_new_user: bool
    attributed: bool
    is_new_attribution: bool
    attributed_staff_id: int | None = None
    attributed_group_id: int | None = None
    visited_at: datetime


class InvitationAttributionItem(BaseModel):
    """Immutable first-touch attribution entry with masked user display."""

    id: int
    user_id: int
    user_public_display: str
    staff_id: int
    bot_id: int
    group_id: int
    group_name: str
    source_invite_id: int
    invite_code: str
    attributed_at: datetime


class InvitationAttributionListResponse(BaseModel):
    """Paginated invitation attribution records."""

    items: list[InvitationAttributionItem]
    total: int
    page: int
    page_size: int


class InvitationStatItem(BaseModel):
    """Per-link separated visit vs effective new-user attribution statistics."""

    invite_link_id: int
    invite_code: str
    deep_link_url: str
    staff_id: int
    bot_id: int
    bot_username: str
    group_id: int
    group_name: str
    status: InviteLinkStatus
    visits_count: int
    new_users_count: int


class InvitationStatisticsResponse(BaseModel):
    """Aggregated invitation statistics separating visits from new users."""

    total_links: int
    active_links: int
    total_visits: int
    total_new_users: int
    start_date: date | None = None
    end_date: date | None = None
    items: list[InvitationStatItem]
