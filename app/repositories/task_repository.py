"""Persistent restart-safe scheduled_tasks repository using FOR UPDATE SKIP LOCKED."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import ScheduledTaskStatus, ScheduledTaskType
from app.models.system import ScheduledTask


class TaskRepository:
    """Data access layer for idempotent persistent scheduled tasks."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def enqueue_task(
        self,
        *,
        task_type: ScheduledTaskType,
        reference_id: int,
        idempotency_key: str,
        scheduled_at: datetime,
        payload: dict[str, Any] | None = None,
        max_retries: int = 3,
    ) -> ScheduledTask:
        insert_stmt = (
            pg_insert(ScheduledTask)
            .values(
                task_type=task_type.value,
                reference_id=reference_id,
                idempotency_key=idempotency_key,
                payload=payload or {},
                scheduled_at=scheduled_at,
                task_status=ScheduledTaskStatus.PENDING.value,
                retry_count=0,
                max_retries=max_retries,
            )
            .on_conflict_do_nothing(index_elements=[ScheduledTask.idempotency_key])
        )
        await self._session.execute(insert_stmt)
        stmt = select(ScheduledTask).where(
            ScheduledTask.idempotency_key == idempotency_key
        )
        return (await self._session.execute(stmt)).scalar_one()

    async def cancel_pending_tasks(
        self,
        *,
        task_type: ScheduledTaskType,
        reference_id: int,
    ) -> int:
        stmt = (
            update(ScheduledTask)
            .where(
                ScheduledTask.task_type == task_type.value,
                ScheduledTask.reference_id == reference_id,
                ScheduledTask.task_status.in_(
                    (
                        ScheduledTaskStatus.PENDING.value,
                        ScheduledTaskStatus.RUNNING.value,
                    )
                ),
            )
            .values(
                task_status=ScheduledTaskStatus.CANCELLED.value,
                locked_by=None,
                locked_at=None,
            )
        )
        result = await self._session.execute(stmt)
        return int(result.rowcount or 0)

    async def claim_due_tasks(
        self,
        *,
        task_types: Sequence[ScheduledTaskType],
        now: datetime,
        worker_id: str,
        lease_timeout_seconds: int = 120,
        limit: int = 50,
    ) -> list[ScheduledTask]:
        stale_cutoff = now - timedelta(seconds=lease_timeout_seconds)
        type_values = tuple(t.value for t in task_types)
        stmt = (
            select(ScheduledTask)
            .where(
                ScheduledTask.task_type.in_(type_values),
                or_(
                    and_(
                        ScheduledTask.task_status == ScheduledTaskStatus.PENDING.value,
                        func.coalesce(
                            ScheduledTask.next_retry_at,
                            ScheduledTask.scheduled_at,
                        )
                        <= now,
                    ),
                    and_(
                        ScheduledTask.task_status == ScheduledTaskStatus.RUNNING.value,
                        ScheduledTask.locked_at.is_not(None),
                        ScheduledTask.locked_at <= stale_cutoff,
                    ),
                ),
            )
            .order_by(ScheduledTask.scheduled_at.asc(), ScheduledTask.id.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        tasks = list((await self._session.execute(stmt)).scalars().all())
        for task in tasks:
            task.task_status = ScheduledTaskStatus.RUNNING.value
            task.locked_by = worker_id
            task.locked_at = now
        if tasks:
            await self._session.flush()
        await self._session.commit()
        return tasks

    async def mark_completed(self, task_id: int, *, executed_at: datetime) -> None:
        task = await self._session.get(ScheduledTask, task_id)
        if task is None:
            return
        task.task_status = ScheduledTaskStatus.COMPLETED.value
        task.executed_at = executed_at
        task.locked_by = None
        task.locked_at = None
        await self._session.commit()

    async def mark_failed(self, task_id: int, *, error: str) -> None:
        task = await self._session.get(ScheduledTask, task_id)
        if task is None:
            return
        task.task_status = ScheduledTaskStatus.FAILED.value
        task.last_error = error
        task.locked_by = None
        task.locked_at = None
        await self._session.commit()

    async def list_tasks_for_reference(
        self,
        reference_id: int,
        *,
        task_type: ScheduledTaskType | None = None,
    ) -> list[ScheduledTask]:
        stmt = (
            select(ScheduledTask)
            .where(ScheduledTask.reference_id == reference_id)
            .order_by(ScheduledTask.id.asc())
        )
        if task_type is not None:
            stmt = stmt.where(ScheduledTask.task_type == task_type.value)
        return list((await self._session.execute(stmt)).scalars().all())
