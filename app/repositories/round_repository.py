"""Repository for gift_rounds, append-only gift_round_events, and immutable gift_round_results."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bot import TelegramGroup
from app.models.enums import (
    AssignmentRole,
    AssignmentStatus,
    ClaimStatus,
    NextRoundStatus,
    RoundEventType,
    RoundStatus,
    StaffStatus,
)
from app.models.packet import RedPacket, RedPacketClaim
from app.models.round import GiftRound, GiftRoundEvent, GiftRoundResult
from app.models.staff import BotAssignment, StaffMember
from app.models.user import User


class RoundRepository:
    """Data access layer for gift rounds, append-only events, and immutable final results."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, round_id: int) -> GiftRound | None:
        return await self._session.get(GiftRound, round_id)

    async def get_by_id_for_update(self, round_id: int) -> GiftRound | None:
        stmt = select(GiftRound).where(GiftRound.id == round_id).with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_packet_id(self, packet_id: int) -> GiftRound | None:
        stmt = select(GiftRound).where(GiftRound.packet_id == packet_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_packet_id_for_update(self, packet_id: int) -> GiftRound | None:
        stmt = select(GiftRound).where(GiftRound.packet_id == packet_id).with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_detail_row(
        self, round_id: int
    ) -> tuple[GiftRound, RedPacket, str] | None:
        stmt = (
            select(GiftRound, RedPacket, TelegramGroup.group_name)
            .join(RedPacket, RedPacket.id == GiftRound.packet_id)
            .join(TelegramGroup, TelegramGroup.id == GiftRound.group_id)
            .where(GiftRound.id == round_id)
        )
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            return None
        return row[0], row[1], str(row[2])

    async def resolve_group_primary_staff_id(self, group_id: int) -> int | None:
        """Return active PRIMARY staff_id assigned to the group's interaction Bot."""
        stmt = (
            select(BotAssignment.staff_id)
            .join(
                TelegramGroup,
                TelegramGroup.interaction_bot_id == BotAssignment.bot_id,
            )
            .join(StaffMember, StaffMember.id == BotAssignment.staff_id)
            .where(
                TelegramGroup.id == group_id,
                TelegramGroup.interaction_bot_id.is_not(None),
                BotAssignment.assignment_role == AssignmentRole.PRIMARY.value,
                BotAssignment.status == AssignmentStatus.ACTIVE.value,
                StaffMember.staff_status == StaffStatus.ACTIVE.value,
            )
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_round(
        self,
        *,
        round_no: str,
        packet_id: int,
        group_id: int,
        staff_id: int,
        funding_source_type: str,
        funding_source_id: int,
        total_amount: Decimal,
        expires_at: datetime,
        parent_round_id: int | None = None,
        round_status: RoundStatus = RoundStatus.PENDING,
        next_round_status: NextRoundStatus = NextRoundStatus.NOT_AVAILABLE,
    ) -> GiftRound:
        gift_round = GiftRound(
            round_no=round_no,
            packet_id=packet_id,
            group_id=group_id,
            staff_id=staff_id,
            funding_source_type=funding_source_type,
            funding_source_id=funding_source_id,
            total_amount=total_amount,
            round_status=round_status.value,
            next_round_status=next_round_status.value,
            parent_round_id=parent_round_id,
            expires_at=expires_at,
        )
        self._session.add(gift_round)
        await self._session.flush()
        return gift_round

    async def append_event(
        self,
        *,
        round_id: int,
        event_type: RoundEventType,
        event_data: dict[str, Any],
        idempotency_key: str,
        point_transaction_id: int | None = None,
        staff_fund_record_id: int | None = None,
    ) -> GiftRoundEvent:
        """Append-only event insert with (round_id, idempotency_key) idempotency guard."""
        stmt = (
            pg_insert(GiftRoundEvent)
            .values(
                round_id=round_id,
                event_type=event_type.value,
                event_data=event_data,
                point_transaction_id=point_transaction_id,
                staff_fund_record_id=staff_fund_record_id,
                idempotency_key=idempotency_key,
            )
            .on_conflict_do_nothing(
                index_elements=[GiftRoundEvent.round_id, GiftRoundEvent.idempotency_key]
            )
        )
        await self._session.execute(stmt)
        fetch_stmt = select(GiftRoundEvent).where(
            GiftRoundEvent.round_id == round_id,
            GiftRoundEvent.idempotency_key == idempotency_key,
        )
        return (await self._session.execute(fetch_stmt)).scalar_one()

    async def get_best_claim_for_round(
        self, round_id: int
    ) -> tuple[RedPacketClaim, User] | None:
        """Return highest claim; tie-break by earliest claimed_at ASC, then smallest id ASC."""
        stmt = (
            select(RedPacketClaim, User)
            .join(User, User.id == RedPacketClaim.user_id)
            .where(RedPacketClaim.round_id == round_id)
            .order_by(
                RedPacketClaim.claim_points.desc(),
                RedPacketClaim.claimed_at.asc(),
                RedPacketClaim.id.asc(),
            )
            .limit(1)
        )
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            return None
        return row[0], row[1]

    async def list_frozen_claims_for_round(self, round_id: int) -> list[RedPacketClaim]:
        """List FROZEN claims ordered deterministically by (user_id ASC, id ASC) to prevent deadlocks."""
        stmt = (
            select(RedPacketClaim)
            .where(
                RedPacketClaim.round_id == round_id,
                RedPacketClaim.claim_status == ClaimStatus.FROZEN.value,
            )
            .order_by(RedPacketClaim.user_id.asc(), RedPacketClaim.id.asc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_result_by_round_id(self, round_id: int) -> GiftRoundResult | None:
        stmt = select(GiftRoundResult).where(GiftRoundResult.round_id == round_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_result(
        self,
        *,
        round_id: int,
        best_user_id: int,
        best_claim_id: int,
        best_claim_points: Decimal,
        rule_version: str,
        lock_trigger_type: str,
        locked_by_user_id: int | None,
        lock_evidence: dict[str, Any],
        determined_at: datetime,
    ) -> GiftRoundResult:
        result = GiftRoundResult(
            round_id=round_id,
            best_user_id=best_user_id,
            best_claim_id=best_claim_id,
            best_claim_points=best_claim_points,
            rule_version=rule_version,
            lock_trigger_type=lock_trigger_type,
            locked_by_user_id=locked_by_user_id,
            lock_evidence=lock_evidence,
            determined_at=determined_at,
        )
        self._session.add(result)
        await self._session.flush()
        return result

    async def list_events(
        self,
        round_id: int,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[GiftRoundEvent], int]:
        count_stmt = select(func.count(GiftRoundEvent.id)).where(
            GiftRoundEvent.round_id == round_id
        )
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(GiftRoundEvent)
            .where(GiftRoundEvent.round_id == round_id)
            .order_by(GiftRoundEvent.id.asc())
            .offset(offset)
            .limit(page_size)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        return rows, total

    async def list_rounds(
        self,
        *,
        group_id: int | None = None,
        round_status: RoundStatus | None = None,
        next_round_status: NextRoundStatus | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[tuple[GiftRound, RedPacket, str]], int]:
        filters = []
        if group_id is not None:
            filters.append(GiftRound.group_id == group_id)
        if round_status is not None:
            filters.append(GiftRound.round_status == round_status.value)
        if next_round_status is not None:
            filters.append(GiftRound.next_round_status == next_round_status.value)

        count_stmt = select(func.count(GiftRound.id))
        if filters:
            count_stmt = count_stmt.where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(GiftRound, RedPacket, TelegramGroup.group_name)
            .join(RedPacket, RedPacket.id == GiftRound.packet_id)
            .join(TelegramGroup, TelegramGroup.id == GiftRound.group_id)
            .order_by(GiftRound.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        if filters:
            stmt = stmt.where(*filters)
        rows = [
            (row[0], row[1], str(row[2]))
            for row in (await self._session.execute(stmt)).all()
        ]
        return rows, total

    async def list_stranded_round_ids(self, *, limit: int = 50) -> list[int]:
        """Find rounds stranded in intermediate states requiring idempotent recovery."""
        stmt = (
            select(GiftRound.id)
            .where(
                GiftRound.round_status.in_(
                    (
                        RoundStatus.BEST_LOCKED.value,
                        RoundStatus.EXPIRED.value,
                        RoundStatus.ROLLBACK.value,
                    )
                )
            )
            .order_by(GiftRound.id.asc())
            .limit(limit)
        )
        return [int(rid) for rid in (await self._session.execute(stmt)).scalars().all()]

    async def list_overdue_active_round_ids(
        self,
        *,
        now: datetime,
        limit: int = 50,
    ) -> list[int]:
        stmt = (
            select(GiftRound.id)
            .where(
                GiftRound.round_status == RoundStatus.ACTIVE.value,
                GiftRound.expires_at <= now,
            )
            .order_by(GiftRound.id.asc())
            .limit(limit)
        )
        return [int(rid) for rid in (await self._session.execute(stmt)).scalars().all()]

    async def list_overdue_offered_round_ids(
        self,
        *,
        now: datetime,
        limit: int = 50,
    ) -> list[int]:
        stmt = (
            select(GiftRound.id)
            .where(
                GiftRound.round_status == RoundStatus.SUCCESS.value,
                GiftRound.next_round_status == NextRoundStatus.OFFERED.value,
                GiftRound.next_round_offer_expires_at.is_not(None),
                GiftRound.next_round_offer_expires_at <= now,
            )
            .order_by(GiftRound.id.asc())
            .limit(limit)
        )
        return [int(rid) for rid in (await self._session.execute(stmt)).scalars().all()]

    async def list_failed_next_rounds(self, *, limit: int = 50) -> list[GiftRound]:
        stmt = (
            select(GiftRound)
            .where(GiftRound.next_round_status == NextRoundStatus.FAILED.value)
            .order_by(GiftRound.id.desc())
            .limit(limit)
        )
        return list((await self._session.execute(stmt)).scalars().all())

