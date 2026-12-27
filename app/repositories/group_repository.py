"""Data access layer for TelegramGroup and GroupBotConfig records."""

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bot import GroupBotConfig, TelegramGroup
from app.models.enums import GroupStatus, RoundStatus
from app.models.packet import RedPacket
from app.models.round import GiftRound
from app.repositories.bot_repository import (
    PENDING_NEXT_ROUND_STATUSES,
    UNFINISHED_PACKET_STATUSES,
    UNFINISHED_ROUND_STATUSES,
)


class GroupRepository:
    """Repository encapsulating TelegramGroup and GroupBotConfig persistence."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, group_id: int) -> TelegramGroup | None:
        return await self._session.get(TelegramGroup, group_id)

    async def get_by_id_for_update(self, group_id: int) -> TelegramGroup | None:
        stmt = select(TelegramGroup).where(TelegramGroup.id == group_id).with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_chat_id(self, telegram_chat_id: int) -> TelegramGroup | None:
        stmt = select(TelegramGroup).where(TelegramGroup.telegram_chat_id == telegram_chat_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_active_by_bot_id(self, bot_id: int) -> TelegramGroup | None:
        stmt = select(TelegramGroup).where(
            TelegramGroup.interaction_bot_id == bot_id,
            TelegramGroup.status == GroupStatus.ACTIVE.value,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_groups(self, *, status: GroupStatus | None = None) -> list[TelegramGroup]:
        stmt = select(TelegramGroup).order_by(TelegramGroup.id.asc())
        if status is not None:
            stmt = stmt.where(TelegramGroup.status == status.value)
        return list((await self._session.execute(stmt)).scalars().all())

    async def create(
        self,
        *,
        telegram_chat_id: int,
        group_name: str,
        interaction_bot_id: int | None = None,
    ) -> TelegramGroup:
        group = TelegramGroup(
            telegram_chat_id=telegram_chat_id,
            group_name=group_name,
            interaction_bot_id=interaction_bot_id,
            status=GroupStatus.ACTIVE.value,
        )
        self._session.add(group)
        await self._session.flush()
        return group

    async def get_config_by_group_id(self, group_id: int) -> GroupBotConfig | None:
        stmt = select(GroupBotConfig).where(GroupBotConfig.group_id == group_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_config_by_group_id_for_update(self, group_id: int) -> GroupBotConfig | None:
        stmt = (
            select(GroupBotConfig)
            .where(GroupBotConfig.group_id == group_id)
            .with_for_update()
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_default_config(self, group_id: int) -> GroupBotConfig:
        config = GroupBotConfig(group_id=group_id)
        self._session.add(config)
        await self._session.flush()
        return config

    async def count_unfinished_packets_for_group(self, group_id: int) -> int:
        stmt = select(func.count(RedPacket.id)).where(
            RedPacket.group_id == group_id,
            RedPacket.status.in_(UNFINISHED_PACKET_STATUSES),
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def count_unfinished_rounds_for_group(self, group_id: int) -> int:
        stmt = select(func.count(GiftRound.id)).where(
            GiftRound.group_id == group_id,
            or_(
                GiftRound.round_status.in_(UNFINISHED_ROUND_STATUSES),
                and_(
                    GiftRound.round_status == RoundStatus.SUCCESS.value,
                    GiftRound.next_round_status.in_(PENDING_NEXT_ROUND_STATUSES),
                ),
            ),
        )
        return int((await self._session.execute(stmt)).scalar_one())
