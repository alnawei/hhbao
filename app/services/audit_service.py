"""Admin-only service for querying immutable audit logs and managing system_settings."""

from datetime import UTC, date, datetime, time, timedelta
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, PermissionDeniedError, ValidationError
from app.repositories.audit_repository import AuditRepository
from app.repositories.bot_repository import BotRepository
from app.repositories.staff_repository import MAX_ASSISTANTS_SETTING_KEY
from app.repositories.system_setting_repository import SystemSettingRepository
from app.schemas.admin import (
    AuditLogItem,
    AuditLogListResponse,
    SystemSettingItem,
    SystemSettingListResponse,
)

SETTING_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,100}$")


def _date_bounds_utc(
    start_date: date | None,
    end_date: date | None,
) -> tuple[datetime | None, datetime | None]:
    if start_date is not None and end_date is not None and end_date < start_date:
        raise ValidationError("end_date must be greater than or equal to start_date")
    start_dt = (
        datetime.combine(start_date, time.min, tzinfo=UTC)
        if start_date is not None
        else None
    )
    end_dt = (
        datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=UTC)
        if end_date is not None
        else None
    )
    return start_dt, end_dt


class AuditService:
    """Manage read-only administrator audit log queries and audited system_settings."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._bot_repo = BotRepository(session)
        self._audit_repo = AuditRepository(session)
        self._setting_repo = SystemSettingRepository(session)

    async def _require_active_admin(self, operator_id: int) -> None:
        if not await self._bot_repo.is_active_admin_user_id(operator_id):
            raise PermissionDeniedError("Operator user is not an active platform administrator")

    async def list_audit_logs(
        self,
        *,
        operator_id: int,
        action_type: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        filter_operator_id: int | None = None,
        transaction_id: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> AuditLogListResponse:
        await self._require_active_admin(operator_id)
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        start_dt, end_dt = _date_bounds_utc(start_date, end_date)
        rows, total = await self._audit_repo.list_logs(
            action_type=action_type,
            target_type=target_type,
            target_id=target_id,
            operator_id=filter_operator_id,
            transaction_id=transaction_id,
            start_dt=start_dt,
            end_dt=end_dt,
            page=page,
            page_size=page_size,
        )
        return AuditLogListResponse(
            items=[AuditLogItem.model_validate(r) for r in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def get_audit_log(self, log_id: int, *, operator_id: int) -> AuditLogItem:
        await self._require_active_admin(operator_id)
        row = await self._audit_repo.get_by_id(log_id)
        if row is None:
            raise NotFoundError(f"Audit log {log_id} not found")
        return AuditLogItem.model_validate(row)

    async def list_system_settings(self, *, operator_id: int) -> SystemSettingListResponse:
        await self._require_active_admin(operator_id)
        rows = await self._setting_repo.list_all()
        return SystemSettingListResponse(
            items=[SystemSettingItem.model_validate(r) for r in rows]
        )

    async def upsert_system_setting(
        self,
        *,
        setting_key: str,
        setting_value: dict[str, Any],
        description: str | None = None,
        operator_id: int,
        source_info: dict[str, Any] | None = None,
    ) -> SystemSettingItem:
        await self._require_active_admin(operator_id)
        clean_key = setting_key.strip()
        if not SETTING_KEY_PATTERN.fullmatch(clean_key):
            raise ValidationError(
                "setting_key must be 1-100 chars using letters, digits, underscore, or hyphen"
            )
        if not isinstance(setting_value, dict):
            raise ValidationError("setting_value must be a JSON object")

        if clean_key == MAX_ASSISTANTS_SETTING_KEY:
            raw_val = setting_value.get("value")
            if isinstance(raw_val, bool) or not isinstance(raw_val, int):
                raise ValidationError(
                    "max_assistants_per_bot setting_value.value must be an integer between 0 and 50"
                )
            if raw_val < 0 or raw_val > 50:
                raise ValidationError(
                    "max_assistants_per_bot setting_value.value must be between 0 and 50"
                )

        row, before_data = await self._setting_repo.upsert(
            clean_key,
            setting_value,
            description=description,
            updated_by=operator_id,
        )
        await self._audit_repo.record(
            action_type="SYSTEM_SETTING_UPDATE",
            target_type="system_setting",
            target_id=clean_key,
            operator_id=operator_id,
            before_data=before_data,
            after_data={
                "setting_value": dict(row.setting_value),
                "description": row.description,
                "updated_by": row.updated_by,
            },
            source_info=source_info,
        )
        await self._session.commit()
        await self._session.refresh(row, attribute_names=["updated_at"])
        return SystemSettingItem.model_validate(row)
