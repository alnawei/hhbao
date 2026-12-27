"""Data access layer for TelegramBot records and safety-check counts."""

from datetime import datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bot import TelegramBot, TelegramGroup
from app.models.enums import (
    AdminStatus,
    BotRuntimeStatus,
    BotStatus,
    BotType,
    GroupStatus,
    NextRoundStatus,
    PacketStatus,
    RoundStatus,
    UserStatus,
)
from app.models.packet import RedPacket
from app.models.round import GiftRound
from app.models.user import AdminUser, User

UNFINISHED_PACKET_STATUSES: tuple[str, ...] = (
    PacketStatus.SCHEDULED.value,
    PacketStatus.PENDING_PUBLISH.value,
    PacketStatus.PUBLISHING.value,
    PacketStatus.ACTIVE.value,
    PacketStatus.SETTLING.value,
)

UNFINISHED_ROUND_STATUSES: tuple[str, ...] = (
    RoundStatus.PENDING.value,
    RoundStatus.ACTIVE.value,
    RoundStatus.BEST_LOCKED.value,
    RoundStatus.EXPIRED.value,
    RoundStatus.ROLLBACK.value,
)

PENDING_NEXT_ROUND_STATUSES: tuple[str, ...] = (
    NextRoundStatus.OFFERED.value,
    NextRoundStatus.CONFIRMED.value,
)


class BotRepository:
    """Repository encapsulating TelegramBot persistence and deactivation guards."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, bot_id: int) -> TelegramBot | None:
        return await self._session.get(TelegramBot, bot_id)

    async def get_by_id_for_update(self, bot_id: int) -> TelegramBot | None:
        stmt = select(TelegramBot).where(TelegramBot.id == bot_id).with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_telegram_bot_id(self, telegram_bot_id: int) -> TelegramBot | None:
        stmt = select(TelegramBot).where(TelegramBot.telegram_bot_id == telegram_bot_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_active_by_type(self, bot_type: BotType) -> TelegramBot | None:
        stmt = select(TelegramBot).where(
            TelegramBot.bot_type == bot_type.value,
            TelegramBot.status == BotStatus.ACTIVE.value,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_active_admin_user_id_by_telegram_id(self, telegram_user_id: int) -> int | None:
        stmt = (
            select(User.id)
            .join(AdminUser, AdminUser.user_id == User.id)
            .where(
                User.telegram_user_id == telegram_user_id,
                User.status == UserStatus.ACTIVE.value,
                AdminUser.status == AdminStatus.ACTIVE.value,
            )
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def is_active_admin_user_id(self, user_id: int) -> bool:
        stmt = (
            select(User.id)
            .join(AdminUser, AdminUser.user_id == User.id)
            .where(
                User.id == user_id,
                User.status == UserStatus.ACTIVE.value,
                AdminUser.status == AdminStatus.ACTIVE.value,
            )
        )
        return (await self._session.execute(stmt)).scalar_one_or_none() is not None

    async def list_bots(
        self,
        *,
        bot_type: BotType | None = None,
        status: BotStatus | None = None,
    ) -> list[TelegramBot]:
        stmt = select(TelegramBot).order_by(TelegramBot.id.asc())
        if bot_type is not None:
            stmt = stmt.where(TelegramBot.bot_type == bot_type.value)
        if status is not None:
            stmt = stmt.where(TelegramBot.status == status.value)
        return list((await self._session.execute(stmt)).scalars().all())

    async def list_active_bots(self) -> list[TelegramBot]:
        return await self.list_bots(status=BotStatus.ACTIVE)

    async def create(
        self,
        *,
        telegram_bot_id: int,
        bot_name: str,
        bot_username: str,
        bot_type: BotType,
        encrypted_token: str,
        webhook_secret: str,
    ) -> TelegramBot:
        bot = TelegramBot(
            telegram_bot_id=telegram_bot_id,
            bot_name=bot_name,
            bot_username=bot_username,
            bot_type=bot_type.value,
            encrypted_token=encrypted_token,
            webhook_secret=webhook_secret,
            status=BotStatus.ACTIVE.value,
            runtime_status=BotRuntimeStatus.STOPPED.value,
        )
        self._session.add(bot)
        await self._session.flush()
        return bot

    async def update_runtime_state(
        self,
        bot: TelegramBot,
        *,
        runtime_status: BotRuntimeStatus,
        last_heartbeat_at: datetime | None = None,
        last_error: str | None = None,
        clear_error: bool = False,
    ) -> TelegramBot:
        bot.runtime_status = runtime_status.value
        if last_heartbeat_at is not None:
            bot.last_heartbeat_at = last_heartbeat_at
        if clear_error:
            bot.last_error = None
        elif last_error is not None:
            bot.last_error = last_error
        await self._session.flush()
        return bot

    async def count_active_groups_for_bot(self, bot_id: int) -> int:
        stmt = select(func.count(TelegramGroup.id)).where(
            TelegramGroup.interaction_bot_id == bot_id,
            TelegramGroup.status == GroupStatus.ACTIVE.value,
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def count_unfinished_packets_for_bot(self, bot_id: int) -> int:
        stmt = select(func.count(RedPacket.id)).where(
            RedPacket.bot_id == bot_id,
            RedPacket.status.in_(UNFINISHED_PACKET_STATUSES),
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def count_unfinished_rounds_for_bot(self, bot_id: int) -> int:
        stmt = (
            select(func.count(GiftRound.id))
            .join(RedPacket, GiftRound.packet_id == RedPacket.id)
            .where(
                RedPacket.bot_id == bot_id,
                or_(
                    GiftRound.round_status.in_(UNFINISHED_ROUND_STATUSES),
                    and_(
                        GiftRound.round_status == RoundStatus.SUCCESS.value,
                        GiftRound.next_round_status.in_(PENDING_NEXT_ROUND_STATUSES),
                    ),
                ),
            )
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def list_active_admin_telegram_ids(self) -> list[int]:
        """Return Telegram user IDs of all active platform administrators."""
        stmt = (
            select(User.telegram_user_id)
            .join(AdminUser, AdminUser.user_id == User.id)
            .where(
                AdminUser.status == AdminStatus.ACTIVE.value,
                User.status == UserStatus.ACTIVE.value,
            )
            .order_by(User.id.asc())
        )
        return [int(tid) for tid in (await self._session.execute(stmt)).scalars().all()]

    async def list_error_bots(self) -> list[TelegramBot]:
        """Return active Bots currently reporting ERROR runtime_status."""
        stmt = (
            select(TelegramBot)
            .where(
                TelegramBot.status == BotStatus.ACTIVE.value,
                TelegramBot.runtime_status == BotRuntimeStatus.ERROR.value,
            )
            .order_by(TelegramBot.id.asc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

