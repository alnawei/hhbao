"""Append-only repository for administrator audit logs."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.system import AdminAuditLog


class AuditRepository:
    """Append-only writer for AdminAuditLog records (never deletes history)."""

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
