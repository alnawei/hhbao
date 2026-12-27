"""Pydantic schemas for Phase 7 admin operations, statistics, reconciliation, audit, settings, tasks, and alerts."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class UserStatsSummary(BaseModel):
    """Platform user counts separating INTERACTION_ACTIVE and SERVICE_ACTIVE."""

    total_users: int
    new_users: int
    active_status_users: int
    frozen_users: int
    disabled_users: int
    interaction_active_users: int
    service_active_users: int
    total_available_points: Decimal
    total_frozen_points: Decimal
    total_user_points: Decimal


class PacketStatsSummary(BaseModel):
    """Red packet operational counts and ledger-aligned point totals."""

    total_packets: int
    normal_packets: int
    welfare_packets: int
    scheduled_packets: int
    published_success_packets: int
    publish_failed_packets: int
    cancelled_packets: int
    claims_count: int
    claim_participants_count: int
    total_created_points: Decimal
    total_released_claim_points: Decimal
    total_frozen_claim_points: Decimal
    total_refunded_claim_points: Decimal
    ledger_distributed_points: Decimal
    ledger_refunded_points: Decimal


class RoundStatsSummary(BaseModel):
    """Gift round operational counts separating round_status and next_round_status."""

    total_rounds: int
    active_rounds: int
    completed_rounds: int
    refunded_rounds: int
    stranded_rounds: int
    next_rounds_created: int
    next_rounds_declined: int
    next_rounds_failed: int


class GroupStatsOverview(BaseModel):
    """Aggregate group and Bot counts."""

    total_groups: int
    active_groups: int
    total_bots: int
    active_bots: int
    interaction_bots: int
    error_bots: int


class GroupStatisticsItem(BaseModel):
    """Per-group operational activity breakdown."""

    group_id: int
    group_name: str
    status: str
    interaction_bot_id: int | None = None
    interaction_bot_username: str | None = None
    packets_count: int
    welfare_packets_count: int
    claims_count: int
    packet_participants_count: int
    interaction_active_users: int
    total_packet_points: Decimal
    total_claimed_points: Decimal


class StaffStatsOverview(BaseModel):
    """Aggregate staff, independent gift fund, invitation, and review counts."""

    total_staff: int
    active_staff: int
    total_staff_fund_available: Decimal
    total_staff_fund_frozen: Decimal
    total_invite_visits: int
    total_attributed_users: int
    pending_reward_reviews: int
    approved_reward_reviews: int
    rejected_reward_reviews: int


class PlatformStatisticsResponse(BaseModel):
    """Full operational statistics overview aligned with database ledgers."""

    start_date: date | None = None
    end_date: date | None = None
    group_id: int | None = None
    users: UserStatsSummary
    packets: PacketStatsSummary
    rounds: RoundStatsSummary
    groups: GroupStatsOverview
    staff: StaffStatsOverview
    group_breakdown: list[GroupStatisticsItem]


class WelfareStatisticsResponse(BaseModel):
    """Welfare red packet activity summary."""

    start_date: date | None = None
    end_date: date | None = None
    group_id: int | None = None
    total_welfare_packets: int
    scheduled_count: int
    active_count: int
    completed_count: int
    refunded_count: int
    cancelled_count: int
    publish_failed_count: int
    total_points: Decimal
    claimed_points: Decimal
    refunded_points: Decimal
    claims_count: int
    participants_count: int


class ReconciliationIssue(BaseModel):
    """Single detected ledger, packet, or round consistency discrepancy."""

    category: str
    target_type: str
    target_id: int
    message: str
    expected: str
    actual: str


class LedgerReconciliationResponse(BaseModel):
    """Full database ledger reconciliation report."""

    checked_at: datetime
    is_consistent: bool
    checked_user_accounts: int
    mismatched_user_accounts: int
    checked_staff_accounts: int
    mismatched_staff_accounts: int
    checked_packets: int
    mismatched_packets: int
    checked_rounds: int
    mismatched_rounds: int
    issues: list[ReconciliationIssue]


class AuditLogItem(BaseModel):
    """Immutable administrator audit log entry."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    operator_id: int | None = None
    action_type: str
    target_type: str
    target_id: str
    transaction_id: int | None = None
    before_data: dict[str, Any] | None = None
    after_data: dict[str, Any] | None = None
    source_info: dict[str, Any] | None = None
    created_at: datetime


class AuditLogListResponse(BaseModel):
    """Paginated administrator audit logs."""

    items: list[AuditLogItem]
    total: int
    page: int
    page_size: int


class SystemSettingItem(BaseModel):
    """Global platform system setting record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    setting_key: str
    setting_value: dict[str, Any]
    description: str | None = None
    updated_by: int | None = None
    updated_at: datetime


class SystemSettingListResponse(BaseModel):
    """List of global platform system settings."""

    items: list[SystemSettingItem]


class SystemSettingUpsertRequest(BaseModel):
    """Create or update a global platform setting."""

    setting_value: dict[str, Any]
    description: str | None = Field(default=None, max_length=500)


class ScheduledTaskItem(BaseModel):
    """Persistent scheduled task entry."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    task_type: str
    reference_id: int
    idempotency_key: str
    payload: dict[str, Any]
    scheduled_at: datetime
    next_retry_at: datetime | None = None
    task_status: str
    retry_count: int
    max_retries: int
    locked_by: str | None = None
    locked_at: datetime | None = None
    last_error: str | None = None
    executed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ScheduledTaskListResponse(BaseModel):
    """Paginated scheduled task list."""

    items: list[ScheduledTaskItem]
    total: int
    page: int
    page_size: int


class TaskRecoveryReport(BaseModel):
    """Summary of one idempotent lease-reclaim and stranded recovery sweep."""

    executed_at: datetime
    stale_tasks_reclaimed: int
    packet_tasks_claimed: int
    packet_tasks_completed: int
    packet_tasks_failed: int
    round_tasks_claimed: int
    round_tasks_completed: int
    round_tasks_failed: int
    stranded_packets_found: int
    stranded_packets_recovered: int
    stranded_packets_failed: int
    stranded_rounds_found: int
    stranded_rounds_recovered: int
    stranded_rounds_failed: int


class AlertItem(BaseModel):
    """Single live operational or ledger integrity anomaly alert."""

    alert_code: str
    severity: Literal["CRITICAL", "WARNING"]
    target_type: str
    target_id: str
    message: str
    occurred_at: datetime | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class AlertSummaryResponse(BaseModel):
    """Live anomaly alert summary."""

    checked_at: datetime
    total_alerts: int
    critical_count: int
    warning_count: int
    counts_by_code: dict[str, int]
    items: list[AlertItem]


class AlertDispatchResponse(BaseModel):
    """Outcome of dispatching deduplicated alerts to active admins."""

    total_alerts: int
    new_alerts_dispatched: int
    admins_notified: int
    skipped_dedup: int
    alerts: list[AlertItem]
