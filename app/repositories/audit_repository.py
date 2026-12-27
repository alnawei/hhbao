"""Append-only repository for administrator audit logs."""

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.system import AdminAuditLog


class AuditRepository:
    """Append-only writer and reader for AdminAuditLog records (never deletes history)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self,
        *,
        action_type: str,
        target_type: str,
        target_id: str | int,
        operator_id: int | None = None,
        transaction_id: int | None = None,
        before_data: dict[str, Any] | None = None,
        after_data: dict[str, Any] | None = None,
        source_info: dict[str, Any] | None = None,
    ) -> AdminAuditLog:
        entry = AdminAuditLog(
            operator_id=operator_id,
            action_type=action_type,
            target_type=target_type,
            target_id=str(target_id),
            transaction_id=transaction_id,
            before_data=before_data,
            after_data=after_data,
            source_info=source_info,
        )
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def get_by_id(self, log_id: int) -> AdminAuditLog | None:
        return await self._session.get(AdminAuditLog, log_id)

    async def list_logs(
        self,
        *,
        action_type: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        operator_id: int | None = None,
        transaction_id: int | None = None,
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[AdminAuditLog], int]:
        filters = []
        if action_type is not None and action_type.strip():
            filters.append(AdminAuditLog.action_type == action_type.strip())
        if target_type is not None and target_type.strip():
            filters.append(AdminAuditLog.target_type == target_type.strip())
        if target_id is not None and target_id.strip():
            filters.append(AdminAuditLog.target_id == target_id.strip())
        if operator_id is not None:
            filters.append(AdminAuditLog.operator_id == operator_id)
        if transaction_id is not None:
            filters.append(AdminAuditLog.transaction_id == transaction_id)
        if start_dt is not None:
            filters.append(AdminAuditLog.created_at >= start_dt)
        if end_dt is not None:
            filters.append(AdminAuditLog.created_at < end_dt)

        count_stmt = select(func.count(AdminAuditLog.id))
        if filters:
            count_stmt = count_stmt.where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(AdminAuditLog)
            .order_by(AdminAuditLog.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        if filters:
            stmt = stmt.where(*filters)
        rows = list((await self._session.execute(stmt)).scalars().all())
        return rows, total

