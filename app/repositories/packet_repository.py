"""Data access layer for red packets and single-claim-per-user claim records."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bot import TelegramGroup
from app.models.enums import PacketStatus, PacketType
from app.models.packet import RedPacket, RedPacketClaim
from app.models.round import GiftRound
from app.models.user import User


class PacketRepository:
    """Repository encapsulating RedPacket and RedPacketClaim persistence."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, packet_id: int) -> RedPacket | None:
        return await self._session.get(RedPacket, packet_id)

    async def get_by_id_for_update(self, packet_id: int) -> RedPacket | None:
        stmt = select(RedPacket).where(RedPacket.id == packet_id).with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_idempotency_key(self, idempotency_key: str) -> RedPacket | None:
        stmt = select(RedPacket).where(RedPacket.idempotency_key == idempotency_key)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_detail_row(
        self, packet_id: int
    ) -> tuple[RedPacket, str, User] | None:
        stmt = (
            select(RedPacket, TelegramGroup.group_name, User)
            .join(TelegramGroup, TelegramGroup.id == RedPacket.group_id)
            .join(User, User.id == RedPacket.creator_user_id)
            .where(RedPacket.id == packet_id)
        )
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            return None
        return row[0], str(row[1]), row[2]

    async def create_packet(
        self,
        *,
        packet_no: str,
        idempotency_key: str,
        group_id: int,
        bot_id: int,
        telegram_chat_id: int,
        creator_user_id: int,
        packet_type: str,
        funding_source_type: str,
        funding_source_id: int,
        total_points: Decimal,
        total_count: int,
        status: str,
        config_snapshot: dict[str, Any],
        expires_at: datetime,
        scheduled_at: datetime | None = None,
        max_retries: int = 3,
    ) -> RedPacket:
        packet = RedPacket(
            packet_no=packet_no,
            idempotency_key=idempotency_key,
            group_id=group_id,
            bot_id=bot_id,
            telegram_chat_id=telegram_chat_id,
            creator_user_id=creator_user_id,
            packet_type=packet_type,
            funding_source_type=funding_source_type,
            funding_source_id=funding_source_id,
            total_points=total_points,
            total_count=total_count,
            status=status,
            config_snapshot=config_snapshot,
            scheduled_at=scheduled_at,
            max_retries=max_retries,
            expires_at=expires_at,
        )
        self._session.add(packet)
        await self._session.flush()
        return packet

    async def list_packets(
        self,
        *,
        group_id: int | None = None,
        status: PacketStatus | None = None,
        packet_type: PacketType | None = None,
        active_only: bool = False,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[tuple[RedPacket, str, User]], int]:
        filters = []
        if group_id is not None:
            filters.append(RedPacket.group_id == group_id)
        if active_only:
            filters.append(RedPacket.status == PacketStatus.ACTIVE.value)
        elif status is not None:
            filters.append(RedPacket.status == status.value)
        if packet_type is not None:
            filters.append(RedPacket.packet_type == packet_type.value)

        count_stmt = select(func.count(RedPacket.id))
        if filters:
            count_stmt = count_stmt.where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(RedPacket, TelegramGroup.group_name, User)
            .join(TelegramGroup, TelegramGroup.id == RedPacket.group_id)
            .join(User, User.id == RedPacket.creator_user_id)
            .order_by(RedPacket.created_at.desc(), RedPacket.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        if filters:
            stmt = stmt.where(*filters)
        rows = [
            (row[0], str(row[1]), row[2])
            for row in (await self._session.execute(stmt)).all()
        ]
        return rows, total

    async def get_claim_by_idempotency_key(
        self, idempotency_key: str
    ) -> RedPacketClaim | None:
        stmt = select(RedPacketClaim).where(
            RedPacketClaim.idempotency_key == idempotency_key
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_claim_by_packet_and_user(
        self, packet_id: int, user_id: int
    ) -> RedPacketClaim | None:
        stmt = select(RedPacketClaim).where(
            RedPacketClaim.packet_id == packet_id,
            RedPacketClaim.user_id == user_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_claim(
        self,
        *,
        packet_id: int,
        user_id: int,
        first_name_snapshot: str,
        claim_points: Decimal,
        claim_status: str,
        idempotency_key: str,
        claimed_at: datetime,
        released_at: datetime | None = None,
        round_id: int | None = None,
    ) -> RedPacketClaim:
        claim = RedPacketClaim(
            packet_id=packet_id,
            round_id=round_id,
            user_id=user_id,
            first_name_snapshot=first_name_snapshot,
            claim_points=claim_points,
            claim_status=claim_status,
            idempotency_key=idempotency_key,
            claimed_at=claimed_at,
            released_at=released_at,
        )
        self._session.add(claim)
        await self._session.flush()
        return claim

    async def list_claims_for_packet(
        self,
        packet_id: int,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[tuple[RedPacketClaim, User]], int]:
        count_stmt = select(func.count(RedPacketClaim.id)).where(
            RedPacketClaim.packet_id == packet_id
        )
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(RedPacketClaim, User)
            .join(User, User.id == RedPacketClaim.user_id)
            .where(RedPacketClaim.packet_id == packet_id)
            .order_by(RedPacketClaim.claimed_at.asc(), RedPacketClaim.id.asc())
            .offset(offset)
            .limit(page_size)
        )
        rows = [(row[0], row[1]) for row in (await self._session.execute(stmt)).all()]
        return rows, total

    async def has_gift_round(self, packet_id: int) -> bool:
        stmt = select(GiftRound.id).where(GiftRound.packet_id == packet_id)
        return (await self._session.execute(stmt)).scalar_one_or_none() is not None

    async def list_stranded_publish_packet_ids(
        self,
        *,
        stale_cutoff: datetime,
        limit: int = 50,
    ) -> list[int]:
        stmt = (
            select(RedPacket.id)
            .where(
                RedPacket.status.in_(
                    (
                        PacketStatus.PUBLISHING.value,
                        PacketStatus.PENDING_PUBLISH.value,
                    )
                ),
                RedPacket.updated_at <= stale_cutoff,
            )
            .order_by(RedPacket.id.asc())
            .limit(limit)
        )
        return [int(pid) for pid in (await self._session.execute(stmt)).scalars().all()]

    async def list_overdue_active_non_round_packet_ids(
        self,
        *,
        now: datetime,
        stale_cutoff: datetime,
        limit: int = 50,
    ) -> list[int]:
        has_round = exists(select(GiftRound.id).where(GiftRound.packet_id == RedPacket.id))
        stmt = (
            select(RedPacket.id)
            .where(
                or_(
                    and_(
                        RedPacket.status == PacketStatus.ACTIVE.value,
                        RedPacket.expires_at <= now,
                    ),
                    and_(
                        RedPacket.status == PacketStatus.SETTLING.value,
                        RedPacket.updated_at <= stale_cutoff,
                    ),
                ),
                ~has_round,
            )
            .order_by(RedPacket.id.asc())
            .limit(limit)
        )
        return [int(pid) for pid in (await self._session.execute(stmt)).scalars().all()]

    async def list_failed_packets(self, *, limit: int = 50) -> list[RedPacket]:
        stmt = (
            select(RedPacket)
            .where(RedPacket.status == PacketStatus.PUBLISH_FAILED.value)
            .order_by(RedPacket.id.desc())
            .limit(limit)
        )
        return list((await self._session.execute(stmt)).scalars().all())

