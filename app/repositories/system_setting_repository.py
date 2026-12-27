"""Repository for global platform system_settings records."""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.system import SystemSetting


class SystemSettingRepository:
    """Data access layer for system_settings key-value configuration."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_all(self) -> list[SystemSetting]:
        stmt = select(SystemSetting).order_by(SystemSetting.setting_key.asc())
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_by_key(self, setting_key: str) -> SystemSetting | None:
        stmt = select(SystemSetting).where(SystemSetting.setting_key == setting_key)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def upsert(
        self,
        setting_key: str,
        setting_value: dict[str, Any],
        *,
        description: str | None = None,
        updated_by: int | None = None,
    ) -> tuple[SystemSetting, dict[str, Any] | None]:
        existing = await self.get_by_key(setting_key)
        before_data: dict[str, Any] | None = None
        if existing is not None:
            before_data = {
                "setting_value": dict(existing.setting_value),
                "description": existing.description,
                "updated_by": existing.updated_by,
            }

        desc_value = (
            description
            if description is not None
            else (existing.description if existing is not None else None)
        )
        insert_stmt = pg_insert(SystemSetting).values(
            setting_key=setting_key,
            setting_value=setting_value,
            description=desc_value,
            updated_by=updated_by,
        )
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[SystemSetting.setting_key],
            set_={
                "setting_value": insert_stmt.excluded.setting_value,
                "description": desc_value,
                "updated_by": updated_by,
                "updated_at": func.now(),
            },
        )
        await self._session.execute(upsert_stmt)
        await self._session.flush()
        row = await self.get_by_key(setting_key)
        assert row is not None
        await self._session.refresh(row, attribute_names=["updated_at"])
        return row, before_data
