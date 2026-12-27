"""Restart-safe persistent task and stranded packet/round recovery service."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from app.core.logging import get_logger
from app.models.enums import ScheduledTaskStatus, ScheduledTaskType
from app.repositories.audit_repository import AuditRepository
from app.repositories.bot_repository import BotRepository
from app.repositories.packet_repository import PacketRepository
from app.repositories.round_repository import RoundRepository
from app.repositories.task_repository import TaskRepository
from app.schemas.admin import ScheduledTaskItem, ScheduledTaskListResponse, TaskRecoveryReport
from app.services.packet_service import PacketService, TelegramPacketPublisher
from app.services.round_service import RoundOfferNotifier, RoundService
from app.tasks.packet_tasks import PacketTaskProcessor
from app.tasks.round_tasks import RoundTaskProcessor

logger = get_logger(__name__)


def _normalize_utc(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


class TaskRecoveryService:
    """Reclaim expired task leases and idempotently recover stranded packets/rounds."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        publisher: TelegramPacketPublisher | None = None,
        offer_notifier: RoundOfferNotifier | None = None,
        lease_timeout_seconds: int = 120,
    ) -> None:
        self._session_factory = session_factory
        self._publisher = publisher
        self._offer_notifier = offer_notifier
        self._lease_timeout_seconds = max(1, lease_timeout_seconds)

    async def list_tasks(
        self,
        session: AsyncSession,
        *,
        operator_id: int,
        task_type: ScheduledTaskType | None = None,
        task_status: ScheduledTaskStatus | None = None,
        reference_id: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> ScheduledTaskListResponse:
        if not await BotRepository(session).is_active_admin_user_id(operator_id):
            raise PermissionDeniedError("Operator user is not an active platform administrator")
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        rows, total = await TaskRepository(session).list_tasks(
            task_type=task_type,
            task_status=task_status,
            reference_id=reference_id,
            page=page,
            page_size=page_size,
        )
        return ScheduledTaskListResponse(
            items=[ScheduledTaskItem.model_validate(r) for r in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def retry_failed_task(
        self,
        session: AsyncSession,
        *,
        task_id: int,
        operator_id: int,
        source_info: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> ScheduledTaskItem:
        if not await BotRepository(session).is_active_admin_user_id(operator_id):
            raise PermissionDeniedError("Operator user is not an active platform administrator")
        current_now = _normalize_utc(now)
        repo = TaskRepository(session)
        existing = await repo.get_by_id(task_id)
        if existing is None:
            raise NotFoundError(f"Scheduled task {task_id} not found")
        if existing.task_status != ScheduledTaskStatus.FAILED.value:
            raise ConflictError(f"Only FAILED tasks can be retried (current: {existing.task_status})")

        before_error = existing.last_error
        task = await repo.reset_failed_task_for_retry(task_id, now=current_now)
        if task is None:
            raise ConflictError("Task state changed concurrently; retry aborted")

        await AuditRepository(session).record(
            action_type="TASK_RETRY",
            target_type="scheduled_task",
            target_id=task.id,
            operator_id=operator_id,
            before_data={
                "task_status": ScheduledTaskStatus.FAILED.value,
                "last_error": before_error,
            },
            after_data={
                "task_status": ScheduledTaskStatus.PENDING.value,
                "next_retry_at": current_now.isoformat(),
            },
            source_info=source_info,
        )
        await session.commit()
        await session.refresh(task, attribute_names=["updated_at"])
        return ScheduledTaskItem.model_validate(task)

    async def run_recovery_sweep(
        self,
        *,
        now: datetime | None = None,
        worker_id: str = "recovery-worker",
        operator_id: int | None = None,
        source_info: dict[str, Any] | None = None,
        limit: int = 50,
    ) -> TaskRecoveryReport:
        current_now = _normalize_utc(now)
        stale_cutoff = current_now - timedelta(seconds=self._lease_timeout_seconds)

        if operator_id is not None:
            async with self._session_factory() as auth_session:
                if not await BotRepository(auth_session).is_active_admin_user_id(operator_id):
                    raise PermissionDeniedError(
                        "Operator user is not an active platform administrator"
                    )

        # 1. Reclaim expired RUNNING leases back to PENDING so due processors pick them up
        async with self._session_factory() as reclaim_session:
            stale_reclaimed = await TaskRepository(reclaim_session).requeue_stale_running_tasks(
                now=current_now,
                lease_timeout_seconds=self._lease_timeout_seconds,
                limit=limit,
            )

        # 2. Execute due persistent packet & round tasks idempotently
        pkt_processor = PacketTaskProcessor(
            session_factory=self._session_factory,
            publisher=self._publisher,
            lease_timeout_seconds=self._lease_timeout_seconds,
        )
        rnd_processor = RoundTaskProcessor(
            session_factory=self._session_factory,
            publisher=self._publisher,
            offer_notifier=self._offer_notifier,
            lease_timeout_seconds=self._lease_timeout_seconds,
        )
        pkt_summary = await pkt_processor.process_due_tasks(
            now=current_now, worker_id=worker_id, limit=limit
        )
        rnd_summary = await rnd_processor.process_due_tasks(
            now=current_now, worker_id=worker_id, limit=limit
        )

        # 3. Recover stranded publishing/settling packets & overdue non-round active packets
        async with self._session_factory() as scan_session:
            pkt_repo = PacketRepository(scan_session)
            stranded_pub_ids = await pkt_repo.list_stranded_publish_packet_ids(
                stale_cutoff=stale_cutoff, limit=limit
            )
            overdue_pkt_ids = await pkt_repo.list_overdue_active_non_round_packet_ids(
                now=current_now, stale_cutoff=stale_cutoff, limit=limit
            )

        stranded_pkts_found = len(stranded_pub_ids) + len(overdue_pkt_ids)
        stranded_pkts_recovered = 0
        stranded_pkts_failed = 0
        for pid in stranded_pub_ids:
            try:
                async with self._session_factory() as work_session:
                    await PacketService(
                        work_session, publisher=self._publisher
                    ).publish_packet(pid, now=current_now)
                stranded_pkts_recovered += 1
            except Exception as exc:
                logger.warning(
                    "stranded_packet_publish_recovery_failed",
                    packet_id=pid,
                    error_type=type(exc).__name__,
                )
                stranded_pkts_failed += 1

        for pid in overdue_pkt_ids:
            try:
                async with self._session_factory() as work_session:
                    await PacketService(
                        work_session, publisher=self._publisher
                    ).expire_packet(pid, now=current_now)
                stranded_pkts_recovered += 1
            except Exception as exc:
                logger.warning(
                    "overdue_packet_expire_recovery_failed",
                    packet_id=pid,
                    error_type=type(exc).__name__,
                )
                stranded_pkts_failed += 1

        # 4. Recover stranded intermediate rounds + overdue ACTIVE & OFFERED rounds
        rnd_rec = await rnd_processor.recover_stranded_rounds(now=current_now, limit=limit)
        async with self._session_factory() as scan_rnd_session:
            rnd_repo = RoundRepository(scan_rnd_session)
            overdue_active_rids = await rnd_repo.list_overdue_active_round_ids(
                now=current_now, limit=limit
            )
            overdue_offered_rids = await rnd_repo.list_overdue_offered_round_ids(
                now=current_now, limit=limit
            )

        stranded_rounds_found = (
            rnd_rec["found"] + len(overdue_active_rids) + len(overdue_offered_rids)
        )
        stranded_rounds_recovered = rnd_rec["recovered"]
        stranded_rounds_failed = rnd_rec["failed"]

        for rid in overdue_active_rids:
            try:
                async with self._session_factory() as work_session:
                    await RoundService(
                        work_session,
                        publisher=self._publisher,
                        offer_notifier=self._offer_notifier,
                    ).expire_round(rid, now=current_now)
                stranded_rounds_recovered += 1
            except Exception as exc:
                logger.warning(
                    "overdue_round_expire_recovery_failed",
                    round_id=rid,
                    error_type=type(exc).__name__,
                )
                stranded_rounds_failed += 1

        for rid in overdue_offered_rids:
            try:
                async with self._session_factory() as work_session:
                    await RoundService(
                        work_session,
                        publisher=self._publisher,
                        offer_notifier=self._offer_notifier,
                    ).decline_next_round(
                        round_id=rid,
                        actor_user_id=None,
                        is_timeout=True,
                        now=current_now,
                    )
                stranded_rounds_recovered += 1
            except Exception as exc:
                logger.warning(
                    "overdue_round_offer_recovery_failed",
                    round_id=rid,
                    error_type=type(exc).__name__,
                )
                stranded_rounds_failed += 1

        report = TaskRecoveryReport(
            executed_at=current_now,
            stale_tasks_reclaimed=stale_reclaimed,
            packet_tasks_claimed=pkt_summary["claimed"],
            packet_tasks_completed=pkt_summary["completed"],
            packet_tasks_failed=pkt_summary["failed"],
            round_tasks_claimed=rnd_summary["claimed"],
            round_tasks_completed=rnd_summary["completed"],
            round_tasks_failed=rnd_summary["failed"],
            stranded_packets_found=stranded_pkts_found,
            stranded_packets_recovered=stranded_pkts_recovered,
            stranded_packets_failed=stranded_pkts_failed,
            stranded_rounds_found=stranded_rounds_found,
            stranded_rounds_recovered=stranded_rounds_recovered,
            stranded_rounds_failed=stranded_rounds_failed,
        )

        # 5. Record audit log when triggered manually by an admin operator
        if operator_id is not None:
            async with self._session_factory() as audit_session:
                await AuditRepository(audit_session).record(
                    action_type="TASK_RECOVERY_RUN",
                    target_type="system",
                    target_id="recovery_sweep",
                    operator_id=operator_id,
                    after_data=report.model_dump(mode="json"),
                    source_info=source_info,
                )
                await audit_session.commit()

        return report
