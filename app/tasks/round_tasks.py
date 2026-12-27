"""Restart-safe persistent task processor for gift round expiry, offer timeout, and recovery."""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.models.enums import ScheduledTaskType
from app.repositories.round_repository import RoundRepository
from app.repositories.task_repository import TaskRepository
from app.services.packet_service import TelegramPacketPublisher
from app.services.round_service import RoundOfferNotifier, RoundService

logger = get_logger(__name__)

ROUND_TASK_TYPES: tuple[ScheduledTaskType, ...] = (
    ScheduledTaskType.ROUND_EXPIRE,
    ScheduledTaskType.NEXT_ROUND_OFFER_EXPIRE,
    ScheduledTaskType.ROUND_RECOVERY,
)


def _normalize_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


class RoundTaskProcessor:
    """Claims and executes due persistent gift round tasks idempotently."""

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
        self._lease_timeout_seconds = lease_timeout_seconds

    async def process_due_tasks(
        self,
        *,
        now: datetime | None = None,
        worker_id: str = "round-worker",
        limit: int = 50,
    ) -> dict[str, int]:
        current_now = _normalize_now(now)
        async with self._session_factory() as claim_session:
            due_tasks = await TaskRepository(claim_session).claim_due_tasks(
                task_types=ROUND_TASK_TYPES,
                now=current_now,
                worker_id=worker_id,
                lease_timeout_seconds=self._lease_timeout_seconds,
                limit=limit,
            )

        summary = {"claimed": len(due_tasks), "completed": 0, "failed": 0}
        for task in due_tasks:
            try:
                async with self._session_factory() as work_session:
                    service = RoundService(
                        work_session,
                        publisher=self._publisher,
                        offer_notifier=self._offer_notifier,
                    )
                    if task.task_type == ScheduledTaskType.ROUND_EXPIRE.value:
                        await service.expire_round(task.reference_id, now=current_now)
                    elif task.task_type == ScheduledTaskType.NEXT_ROUND_OFFER_EXPIRE.value:
                        await service.decline_next_round(
                            round_id=task.reference_id,
                            actor_user_id=None,
                            is_timeout=True,
                            now=current_now,
                        )
                    elif task.task_type == ScheduledTaskType.ROUND_RECOVERY.value:
                        await service.recover_round(task.reference_id, now=current_now)
                async with self._session_factory() as done_session:
                    await TaskRepository(done_session).mark_completed(
                        task.id, executed_at=current_now
                    )
                summary["completed"] += 1
            except Exception as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "round_task_execution_failed",
                    task_id=task.id,
                    task_type=task.task_type,
                    reference_id=task.reference_id,
                    error_type=type(exc).__name__,
                )
                async with self._session_factory() as fail_session:
                    await TaskRepository(fail_session).mark_failed(task.id, error=error_msg)
                summary["failed"] += 1
        return summary

    async def recover_stranded_rounds(
        self,
        *,
        now: datetime | None = None,
        limit: int = 50,
    ) -> dict[str, int]:
        """Find and idempotently recover rounds stranded in BEST_LOCKED, EXPIRED, or ROLLBACK."""
        current_now = _normalize_now(now)
        async with self._session_factory() as session:
            stranded_ids = await RoundRepository(session).list_stranded_round_ids(limit=limit)

        summary = {"found": len(stranded_ids), "recovered": 0, "failed": 0}
        for round_id in stranded_ids:
            try:
                async with self._session_factory() as work_session:
                    service = RoundService(
                        work_session,
                        publisher=self._publisher,
                        offer_notifier=self._offer_notifier,
                    )
                    await service.recover_round(round_id, now=current_now)
                summary["recovered"] += 1
            except Exception as exc:
                logger.warning(
                    "round_recovery_failed",
                    round_id=round_id,
                    error_type=type(exc).__name__,
                )
                summary["failed"] += 1
        return summary
