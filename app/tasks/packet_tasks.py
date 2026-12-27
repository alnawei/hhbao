"""Restart-safe persistent task processor for scheduled publish, retry, and expiry."""

import asyncio
from contextlib import suppress
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.models.enums import ScheduledTaskType
from app.repositories.task_repository import TaskRepository
from app.services.packet_service import PacketService, TelegramPacketPublisher

logger = get_logger(__name__)

PACKET_TASK_TYPES: tuple[ScheduledTaskType, ...] = (
    ScheduledTaskType.PACKET_SCHEDULED_PUBLISH,
    ScheduledTaskType.PACKET_PUBLISH_RETRY,
    ScheduledTaskType.PACKET_EXPIRE,
)


class PacketTaskProcessor:
    """Claims and executes due persistent packet tasks idempotently."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        publisher: TelegramPacketPublisher | None = None,
        lease_timeout_seconds: int = 120,
    ) -> None:
        self._session_factory = session_factory
        self._publisher = publisher
        self._lease_timeout_seconds = lease_timeout_seconds

    async def process_due_tasks(
        self,
        *,
        now: datetime | None = None,
        worker_id: str = "packet-worker",
        limit: int = 50,
    ) -> dict[str, int]:
        current_now = (
            now.astimezone(UTC)
            if now is not None and now.tzinfo is not None
            else (now.replace(tzinfo=UTC) if now is not None else datetime.now(UTC))
        )
        async with self._session_factory() as claim_session:
            due_tasks = await TaskRepository(claim_session).claim_due_tasks(
                task_types=PACKET_TASK_TYPES,
                now=current_now,
                worker_id=worker_id,
                lease_timeout_seconds=self._lease_timeout_seconds,
                limit=limit,
            )

        summary = {"claimed": len(due_tasks), "completed": 0, "failed": 0}
        for task in due_tasks:
            try:
                async with self._session_factory() as work_session:
                    service = PacketService(work_session, publisher=self._publisher)
                    if task.task_type in {
                        ScheduledTaskType.PACKET_SCHEDULED_PUBLISH.value,
                        ScheduledTaskType.PACKET_PUBLISH_RETRY.value,
                    }:
                        await service.publish_packet(task.reference_id, now=current_now)
                    elif task.task_type == ScheduledTaskType.PACKET_EXPIRE.value:
                        await service.expire_packet(task.reference_id, now=current_now)
                async with self._session_factory() as done_session:
                    await TaskRepository(done_session).mark_completed(
                        task.id, executed_at=current_now
                    )
                summary["completed"] += 1
            except Exception as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "packet_task_execution_failed",
                    task_id=task.id,
                    task_type=task.task_type,
                    reference_id=task.reference_id,
                    error_type=type(exc).__name__,
                )
                async with self._session_factory() as fail_session:
                    await TaskRepository(fail_session).mark_failed(task.id, error=error_msg)
                summary["failed"] += 1
        return summary


class PacketTaskRunner:
    """Optional background polling runner for persistent packet, round, and recovery tasks."""

    def __init__(
        self,
        processor: PacketTaskProcessor,
        *,
        round_processor: object | None = None,
        recovery_service: object | None = None,
        recovery_interval_seconds: float = 30.0,
        poll_interval_seconds: float = 2.0,
        worker_id: str = "app-packet-runner",
    ) -> None:
        self._processor = processor
        self._round_processor = round_processor
        self._recovery_service = recovery_service
        self._recovery_interval_seconds = max(5.0, recovery_interval_seconds)
        self._poll_interval_seconds = max(0.5, poll_interval_seconds)
        self._worker_id = worker_id
        self._task: asyncio.Task[None] | None = None
        self._stopped = asyncio.Event()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopped.clear()
        self._task = asyncio.create_task(self._loop(), name="packet-task-runner")

    async def stop(self) -> None:
        self._stopped.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
        self._task = None

    async def _loop(self) -> None:
        loop = asyncio.get_running_loop()
        last_recovery_at = loop.time()
        if self._recovery_service is not None:
            try:
                await self._recovery_service.run_recovery_sweep(  # type: ignore[attr-defined]
                    worker_id=self._worker_id
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "startup_recovery_sweep_failed",
                    error_type=type(exc).__name__,
                )
        elif self._round_processor is not None:
            try:
                await self._round_processor.recover_stranded_rounds()  # type: ignore[attr-defined]
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "round_startup_recovery_failed",
                    error_type=type(exc).__name__,
                )
        while not self._stopped.is_set():
            try:
                if (
                    self._recovery_service is not None
                    and (loop.time() - last_recovery_at) >= self._recovery_interval_seconds
                ):
                    await self._recovery_service.run_recovery_sweep(  # type: ignore[attr-defined]
                        worker_id=self._worker_id
                    )
                    last_recovery_at = loop.time()
                else:
                    await self._processor.process_due_tasks(worker_id=self._worker_id)
                    if self._round_processor is not None:
                        await self._round_processor.process_due_tasks(  # type: ignore[attr-defined]
                            worker_id=self._worker_id
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "packet_task_runner_iteration_failed",
                    error_type=type(exc).__name__,
                )
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stopped.wait(),
                    timeout=self._poll_interval_seconds,
                )

