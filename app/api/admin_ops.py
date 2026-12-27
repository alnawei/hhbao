"""Admin-only REST API routes for statistics, reconciliation, audit logs, system settings, tasks, and alerts."""

from datetime import date

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_alert_service,
    get_audit_service,
    get_statistics_service,
    get_task_recovery_service,
    require_api_key,
    require_operator_id,
)
from app.core.database import get_db_session
from app.models.enums import ScheduledTaskStatus, ScheduledTaskType
from app.schemas.admin import (
    AlertDispatchResponse,
    AlertSummaryResponse,
    AuditLogItem,
    AuditLogListResponse,
    LedgerReconciliationResponse,
    PlatformStatisticsResponse,
    ScheduledTaskItem,
    ScheduledTaskListResponse,
    SystemSettingItem,
    SystemSettingListResponse,
    SystemSettingUpsertRequest,
    TaskRecoveryReport,
    WelfareStatisticsResponse,
)
from app.services.alert_service import AlertService
from app.services.audit_service import AuditService
from app.services.statistics_service import StatisticsService
from app.services.task_recovery_service import TaskRecoveryService

router = APIRouter(
    prefix="/api/v1",
    tags=["admin-ops"],
    dependencies=[Depends(require_api_key)],
)


# -------------------- Operational Statistics & Reconciliation -------------------- #
@router.get("/statistics/overview", response_model=PlatformStatisticsResponse)
async def get_statistics_overview(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    group_id: int | None = Query(default=None, gt=0),
    operator_id: int = Depends(require_operator_id),
    statistics_service: StatisticsService = Depends(get_statistics_service),
) -> PlatformStatisticsResponse:
    return await statistics_service.get_platform_statistics(
        operator_id=operator_id,
        start_date=start_date,
        end_date=end_date,
        group_id=group_id,
    )


@router.get("/statistics/welfare", response_model=WelfareStatisticsResponse)
async def get_statistics_welfare(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    group_id: int | None = Query(default=None, gt=0),
    operator_id: int = Depends(require_operator_id),
    statistics_service: StatisticsService = Depends(get_statistics_service),
) -> WelfareStatisticsResponse:
    return await statistics_service.get_welfare_statistics(
        operator_id=operator_id,
        start_date=start_date,
        end_date=end_date,
        group_id=group_id,
    )


@router.get("/statistics/reconciliation", response_model=LedgerReconciliationResponse)
async def get_statistics_reconciliation(
    operator_id: int = Depends(require_operator_id),
    statistics_service: StatisticsService = Depends(get_statistics_service),
) -> LedgerReconciliationResponse:
    return await statistics_service.check_ledger_reconciliation(operator_id=operator_id)


# -------------------- Audit Logs -------------------- #
@router.get("/audit-logs", response_model=AuditLogListResponse)
async def list_audit_logs(
    action_type: str | None = Query(default=None),
    target_type: str | None = Query(default=None),
    target_id: str | None = Query(default=None),
    filter_operator_id: int | None = Query(default=None, alias="operator_id", gt=0),
    transaction_id: int | None = Query(default=None, gt=0),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    operator_id: int = Depends(require_operator_id),
    audit_service: AuditService = Depends(get_audit_service),
) -> AuditLogListResponse:
    return await audit_service.list_audit_logs(
        operator_id=operator_id,
        action_type=action_type,
        target_type=target_type,
        target_id=target_id,
        filter_operator_id=filter_operator_id,
        transaction_id=transaction_id,
        start_date=start_date,
        end_date=end_date,
        page=page,
        page_size=page_size,
    )


@router.get("/audit-logs/{log_id}", response_model=AuditLogItem)
async def get_audit_log(
    log_id: int,
    operator_id: int = Depends(require_operator_id),
    audit_service: AuditService = Depends(get_audit_service),
) -> AuditLogItem:
    return await audit_service.get_audit_log(log_id, operator_id=operator_id)


# -------------------- System Settings -------------------- #
@router.get("/admin/settings", response_model=SystemSettingListResponse)
async def list_system_settings(
    operator_id: int = Depends(require_operator_id),
    audit_service: AuditService = Depends(get_audit_service),
) -> SystemSettingListResponse:
    return await audit_service.list_system_settings(operator_id=operator_id)


@router.put("/admin/settings/{setting_key}", response_model=SystemSettingItem)
async def upsert_system_setting(
    setting_key: str,
    payload: SystemSettingUpsertRequest,
    operator_id: int = Depends(require_operator_id),
    audit_service: AuditService = Depends(get_audit_service),
) -> SystemSettingItem:
    return await audit_service.upsert_system_setting(
        setting_key=setting_key,
        setting_value=payload.setting_value,
        description=payload.description,
        operator_id=operator_id,
        source_info={"channel": "rest_api"},
    )


# -------------------- Scheduled Tasks & Recovery (static /recover before /{task_id}/retry) -------------------- #
@router.get("/admin/tasks", response_model=ScheduledTaskListResponse)
async def list_scheduled_tasks(
    task_type: ScheduledTaskType | None = Query(default=None),
    task_status: ScheduledTaskStatus | None = Query(default=None),
    reference_id: int | None = Query(default=None, gt=0),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    operator_id: int = Depends(require_operator_id),
    session: AsyncSession = Depends(get_db_session),
    recovery_service: TaskRecoveryService = Depends(get_task_recovery_service),
) -> ScheduledTaskListResponse:
    return await recovery_service.list_tasks(
        session,
        operator_id=operator_id,
        task_type=task_type,
        task_status=task_status,
        reference_id=reference_id,
        page=page,
        page_size=page_size,
    )


@router.post("/admin/tasks/recover", response_model=TaskRecoveryReport)
async def trigger_task_recovery(
    operator_id: int = Depends(require_operator_id),
    recovery_service: TaskRecoveryService = Depends(get_task_recovery_service),
) -> TaskRecoveryReport:
    return await recovery_service.run_recovery_sweep(
        worker_id=f"admin-api-{operator_id}",
        operator_id=operator_id,
        source_info={"channel": "rest_api"},
    )


@router.post("/admin/tasks/{task_id}/retry", response_model=ScheduledTaskItem)
async def retry_failed_task(
    task_id: int,
    operator_id: int = Depends(require_operator_id),
    session: AsyncSession = Depends(get_db_session),
    recovery_service: TaskRecoveryService = Depends(get_task_recovery_service),
) -> ScheduledTaskItem:
    return await recovery_service.retry_failed_task(
        session,
        task_id=task_id,
        operator_id=operator_id,
        source_info={"channel": "rest_api"},
    )


# -------------------- Anomaly Alerts -------------------- #
@router.get("/admin/alerts", response_model=AlertSummaryResponse)
async def list_admin_alerts(
    operator_id: int = Depends(require_operator_id),
    session: AsyncSession = Depends(get_db_session),
    alert_service: AlertService = Depends(get_alert_service),
) -> AlertSummaryResponse:
    return await alert_service.list_alerts(session, operator_id=operator_id)


@router.post("/admin/alerts/notify", response_model=AlertDispatchResponse)
async def notify_admin_alerts(
    request: Request,
    operator_id: int = Depends(require_operator_id),
    session: AsyncSession = Depends(get_db_session),
    alert_service: AlertService = Depends(get_alert_service),
) -> AlertDispatchResponse:
    return await alert_service.dispatch_admin_alerts(
        session,
        operator_id=operator_id,
        notifier=getattr(request.app.state, "bot_manager", None),
        redis_client=getattr(request.app.state, "redis_client", None),
    )
