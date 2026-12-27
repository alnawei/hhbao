"""Repository for staff members, bot assignments, system settings, statistics, and reward reviews."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bot import TelegramBot, TelegramGroup
from app.models.enums import (
    ActivityType,
    AssignmentRole,
    AssignmentStatus,
    GroupStatus,
    PacketStatus,
    StaffStatus,
    UserStatus,
)
from app.models.invitation import InvitationAttribution, InvitationVisit
from app.models.packet import RedPacket, RedPacketClaim
from app.models.staff import BotAssignment, StaffMember, StaffRewardReview, StaffStatistic
from app.models.system import SystemSetting
from app.models.user import User, UserActivityLog
from app.utils.decimal_utils import TWO_PLACES, ZERO

MAX_ASSISTANTS_SETTING_KEY = "max_assistants_per_bot"
DEFAULT_MAX_ASSISTANTS_PER_BOT = 5


class StaffRepository:
    """Data access layer for Phase 6 staff management and isolated performance statistics."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, staff_id: int) -> StaffMember | None:
        return await self._session.get(StaffMember, staff_id)

    async def get_by_id_for_update(self, staff_id: int) -> StaffMember | None:
        stmt = select(StaffMember).where(StaffMember.id == staff_id).with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_user_id(self, user_id: int) -> StaffMember | None:
        stmt = select(StaffMember).where(StaffMember.user_id == user_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_active_by_user_id(self, user_id: int) -> StaffMember | None:
        stmt = (
            select(StaffMember)
            .join(User, User.id == StaffMember.user_id)
            .where(
                StaffMember.user_id == user_id,
                StaffMember.staff_status == StaffStatus.ACTIVE.value,
                User.status == UserStatus.ACTIVE.value,
            )
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_active_by_telegram_user_id(
        self, telegram_user_id: int
    ) -> StaffMember | None:
        stmt = (
            select(StaffMember)
            .join(User, User.id == StaffMember.user_id)
            .where(
                User.telegram_user_id == telegram_user_id,
                User.status == UserStatus.ACTIVE.value,
                StaffMember.staff_status == StaffStatus.ACTIVE.value,
            )
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_staff(self, user_id: int) -> StaffMember:
        staff = StaffMember(user_id=user_id, staff_status=StaffStatus.ACTIVE.value)
        self._session.add(staff)
        await self._session.flush()
        return staff

    async def list_staff(
        self,
        *,
        status: StaffStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[tuple[StaffMember, User]], int]:
        filters = []
        if status is not None:
            filters.append(StaffMember.staff_status == status.value)

        count_stmt = select(func.count(StaffMember.id))
        if filters:
            count_stmt = count_stmt.where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(StaffMember, User)
            .join(User, User.id == StaffMember.user_id)
            .order_by(StaffMember.id.asc())
            .offset(offset)
            .limit(page_size)
        )
        if filters:
            stmt = stmt.where(*filters)
        rows = [(r[0], r[1]) for r in (await self._session.execute(stmt)).all()]
        return rows, total

    # -------------------- System Settings -------------------- #
    async def get_max_assistants_setting(self) -> SystemSetting | None:
        stmt = select(SystemSetting).where(
            SystemSetting.setting_key == MAX_ASSISTANTS_SETTING_KEY
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_max_assistants_per_bot(self) -> int:
        row = await self.get_max_assistants_setting()
        if row is None or not isinstance(row.setting_value, dict):
            return DEFAULT_MAX_ASSISTANTS_PER_BOT
        raw = row.setting_value.get("value", DEFAULT_MAX_ASSISTANTS_PER_BOT)
        try:
            parsed = int(raw)
        except (TypeError, ValueError):
            return DEFAULT_MAX_ASSISTANTS_PER_BOT
        return max(0, parsed)

    async def set_max_assistants_per_bot(
        self, value: int, *, updated_by: int
    ) -> SystemSetting:
        insert_stmt = pg_insert(SystemSetting).values(
            setting_key=MAX_ASSISTANTS_SETTING_KEY,
            setting_value={"value": value},
            description="每个群互动 Bot 默认最多允许的协助人员数量",
            updated_by=updated_by,
        )
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[SystemSetting.setting_key],
            set_={
                "setting_value": insert_stmt.excluded.setting_value,
                "updated_by": updated_by,
                "updated_at": func.now(),
            },
        )
        await self._session.execute(upsert_stmt)
        await self._session.flush()
        row = await self.get_max_assistants_setting()
        assert row is not None
        return row

    # -------------------- Bot Assignments -------------------- #
    async def lock_bot_for_update(self, bot_id: int) -> TelegramBot | None:
        stmt = select(TelegramBot).where(TelegramBot.id == bot_id).with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_assignment_by_id(self, assignment_id: int) -> BotAssignment | None:
        return await self._session.get(BotAssignment, assignment_id)

    async def get_active_assignment(
        self, bot_id: int, staff_id: int
    ) -> BotAssignment | None:
        stmt = select(BotAssignment).where(
            BotAssignment.bot_id == bot_id,
            BotAssignment.staff_id == staff_id,
            BotAssignment.status == AssignmentStatus.ACTIVE.value,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_active_primary(self, bot_id: int) -> BotAssignment | None:
        stmt = select(BotAssignment).where(
            BotAssignment.bot_id == bot_id,
            BotAssignment.assignment_role == AssignmentRole.PRIMARY.value,
            BotAssignment.status == AssignmentStatus.ACTIVE.value,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def count_active_assistants(self, bot_id: int) -> int:
        stmt = select(func.count(BotAssignment.id)).where(
            BotAssignment.bot_id == bot_id,
            BotAssignment.assignment_role == AssignmentRole.ASSISTANT.value,
            BotAssignment.status == AssignmentStatus.ACTIVE.value,
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def create_assignment(
        self, *, bot_id: int, staff_id: int, assignment_role: AssignmentRole
    ) -> BotAssignment:
        row = BotAssignment(
            bot_id=bot_id,
            staff_id=staff_id,
            assignment_role=assignment_role.value,
            status=AssignmentStatus.ACTIVE.value,
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def deactivate_assignments_for_staff(self, staff_id: int) -> int:
        stmt = (
            update(BotAssignment)
            .where(
                BotAssignment.staff_id == staff_id,
                BotAssignment.status == AssignmentStatus.ACTIVE.value,
            )
            .values(status=AssignmentStatus.INACTIVE.value)
        )
        result = await self._session.execute(stmt)
        return int(result.rowcount or 0)

    async def list_assignments_for_staff(
        self, staff_id: int, *, active_only: bool = True
    ) -> list[tuple[BotAssignment, TelegramBot, TelegramGroup | None]]:
        stmt = (
            select(BotAssignment, TelegramBot, TelegramGroup)
            .join(TelegramBot, TelegramBot.id == BotAssignment.bot_id)
            .outerjoin(
                TelegramGroup,
                (TelegramGroup.interaction_bot_id == TelegramBot.id)
                & (TelegramGroup.status == GroupStatus.ACTIVE.value),
            )
            .where(BotAssignment.staff_id == staff_id)
            .order_by(BotAssignment.id.asc())
        )
        if active_only:
            stmt = stmt.where(BotAssignment.status == AssignmentStatus.ACTIVE.value)
        return [(r[0], r[1], r[2]) for r in (await self._session.execute(stmt)).all()]

    async def list_assignments_for_bot(
        self, bot_id: int, *, active_only: bool = True
    ) -> list[tuple[BotAssignment, StaffMember, User]]:
        stmt = (
            select(BotAssignment, StaffMember, User)
            .join(StaffMember, StaffMember.id == BotAssignment.staff_id)
            .join(User, User.id == StaffMember.user_id)
            .where(BotAssignment.bot_id == bot_id)
            .order_by(BotAssignment.assignment_role.asc(), BotAssignment.id.asc())
        )
        if active_only:
            stmt = stmt.where(BotAssignment.status == AssignmentStatus.ACTIVE.value)
        return [(r[0], r[1], r[2]) for r in (await self._session.execute(stmt)).all()]

    async def list_authorized_bot_groups_for_staff(
        self, staff_id: int
    ) -> list[tuple[BotAssignment, TelegramBot, TelegramGroup]]:
        stmt = (
            select(BotAssignment, TelegramBot, TelegramGroup)
            .join(TelegramBot, TelegramBot.id == BotAssignment.bot_id)
            .join(
                TelegramGroup,
                (TelegramGroup.interaction_bot_id == TelegramBot.id)
                & (TelegramGroup.status == GroupStatus.ACTIVE.value),
            )
            .where(
                BotAssignment.staff_id == staff_id,
                BotAssignment.status == AssignmentStatus.ACTIVE.value,
            )
            .order_by(TelegramGroup.id.asc())
        )
        return [(r[0], r[1], r[2]) for r in (await self._session.execute(stmt)).all()]

    async def is_staff_assigned_to_group(self, staff_id: int, group_id: int) -> bool:
        stmt = (
            select(BotAssignment.id)
            .join(
                TelegramGroup,
                TelegramGroup.interaction_bot_id == BotAssignment.bot_id,
            )
            .where(
                BotAssignment.staff_id == staff_id,
                BotAssignment.status == AssignmentStatus.ACTIVE.value,
                TelegramGroup.id == group_id,
                TelegramGroup.status == GroupStatus.ACTIVE.value,
            )
        )
        return (await self._session.execute(stmt)).scalar_one_or_none() is not None

    # -------------------- Performance Statistics -------------------- #
    async def compute_group_metrics(
        self,
        *,
        staff_id: int,
        bot_id: int,
        group_id: int,
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
    ) -> dict[str, Any]:
        """Compute non-gambling staff performance metrics separated by activity type."""
        visit_filters = [
            InvitationVisit.staff_id == staff_id,
            InvitationVisit.bot_id == bot_id,
            InvitationVisit.group_id == group_id,
        ]
        attr_filters = [
            InvitationAttribution.staff_id == staff_id,
            InvitationAttribution.bot_id == bot_id,
            InvitationAttribution.group_id == group_id,
        ]
        inter_filters = [
            UserActivityLog.activity_type == ActivityType.INTERACTION_ACTIVE.value,
            UserActivityLog.group_id == group_id,
        ]
        svc_filters = [
            UserActivityLog.activity_type == ActivityType.SERVICE_ACTIVE.value,
            InvitationAttribution.staff_id == staff_id,
            InvitationAttribution.group_id == group_id,
        ]
        pkt_filters = [
            RedPacket.group_id == group_id,
            RedPacket.status.notin_(
                [PacketStatus.CANCELLED.value, PacketStatus.PUBLISH_FAILED.value]
            ),
        ]
        claim_filters = [RedPacket.group_id == group_id]

        if start_dt is not None:
            visit_filters.append(InvitationVisit.visited_at >= start_dt)
            attr_filters.append(InvitationAttribution.attributed_at >= start_dt)
            inter_filters.append(UserActivityLog.created_at >= start_dt)
            svc_filters.append(UserActivityLog.created_at >= start_dt)
            pkt_filters.append(RedPacket.created_at >= start_dt)
            claim_filters.append(RedPacketClaim.claimed_at >= start_dt)
        if end_dt is not None:
            visit_filters.append(InvitationVisit.visited_at < end_dt)
            attr_filters.append(InvitationAttribution.attributed_at < end_dt)
            inter_filters.append(UserActivityLog.created_at < end_dt)
            svc_filters.append(UserActivityLog.created_at < end_dt)
            pkt_filters.append(RedPacket.created_at < end_dt)
            claim_filters.append(RedPacketClaim.claimed_at < end_dt)

        visits_count = int(
            (await self._session.execute(select(func.count(InvitationVisit.id)).where(*visit_filters))).scalar_one()
        )
        new_users_count = int(
            (await self._session.execute(select(func.count(InvitationAttribution.id)).where(*attr_filters))).scalar_one()
        )
        inter_user_ids = set(
            (await self._session.execute(select(UserActivityLog.user_id).where(*inter_filters).distinct()))
            .scalars()
            .all()
        )
        svc_user_ids = set(
            (
                await self._session.execute(
                    select(UserActivityLog.user_id)
                    .join(
                        InvitationAttribution,
                        InvitationAttribution.user_id == UserActivityLog.user_id,
                    )
                    .where(*svc_filters)
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        pkt_row = (
            await self._session.execute(
                select(
                    func.count(RedPacket.id),
                    func.coalesce(func.sum(RedPacket.total_points), ZERO),
                ).where(*pkt_filters)
            )
        ).one()
        participants_count = int(
            (
                await self._session.execute(
                    select(func.count(func.distinct(RedPacketClaim.user_id)))
                    .join(RedPacket, RedPacket.id == RedPacketClaim.packet_id)
                    .where(*claim_filters)
                )
            ).scalar_one()
        )

        return {
            "invite_visits_count": visits_count,
            "new_users_count": new_users_count,
            "interaction_active_users_count": len(inter_user_ids),
            "service_active_users_count": len(svc_user_ids),
            "active_users_count": len(inter_user_ids | svc_user_ids),
            "packets_count": int(pkt_row[0]),
            "packet_participants_count": participants_count,
            "total_packet_points": Decimal(pkt_row[1]).quantize(TWO_PLACES),
            "_inter_ids": inter_user_ids,
            "_svc_ids": svc_user_ids,
        }

    async def upsert_daily_statistic(
        self,
        *,
        staff_id: int,
        bot_id: int,
        group_id: int,
        stat_date: date,
        invite_visits_count: int,
        new_users_count: int,
        active_users_count: int,
        packets_count: int,
        packet_participants_count: int,
    ) -> None:
        insert_stmt = pg_insert(StaffStatistic).values(
            staff_id=staff_id,
            bot_id=bot_id,
            group_id=group_id,
            stat_date=stat_date,
            invite_visits_count=invite_visits_count,
            new_users_count=new_users_count,
            active_users_count=active_users_count,
            packets_count=packets_count,
            packet_participants_count=packet_participants_count,
        )
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[
                StaffStatistic.staff_id,
                StaffStatistic.bot_id,
                StaffStatistic.group_id,
                StaffStatistic.stat_date,
            ],
            set_={
                "invite_visits_count": invite_visits_count,
                "new_users_count": new_users_count,
                "active_users_count": active_users_count,
                "packets_count": packets_count,
                "packet_participants_count": packet_participants_count,
                "updated_at": func.now(),
            },
        )
        await self._session.execute(upsert_stmt)

    # -------------------- Reward Reviews -------------------- #
    async def create_reward_review(
        self,
        *,
        staff_id: int,
        period_start: date,
        period_end: date,
        reward_points: Decimal,
        review_status: str,
        review_note: str | None = None,
    ) -> StaffRewardReview:
        row = StaffRewardReview(
            staff_id=staff_id,
            period_start=period_start,
            period_end=period_end,
            reward_points=reward_points,
            review_status=review_status,
            review_note=review_note,
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def get_reward_review_by_id(self, review_id: int) -> StaffRewardReview | None:
        return await self._session.get(StaffRewardReview, review_id)

    async def get_reward_review_for_update(self, review_id: int) -> StaffRewardReview | None:
        stmt = (
            select(StaffRewardReview)
            .where(StaffRewardReview.id == review_id)
            .with_for_update()
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_reward_reviews(
        self,
        *,
        staff_id: int | None = None,
        review_status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[StaffRewardReview], int]:
        filters = []
        if staff_id is not None:
            filters.append(StaffRewardReview.staff_id == staff_id)
        if review_status is not None:
            filters.append(StaffRewardReview.review_status == review_status)

        count_stmt = select(func.count(StaffRewardReview.id))
        if filters:
            count_stmt = count_stmt.where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(StaffRewardReview)
            .order_by(StaffRewardReview.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        if filters:
            stmt = stmt.where(*filters)
        rows = list((await self._session.execute(stmt)).scalars().all())
        return rows, total
