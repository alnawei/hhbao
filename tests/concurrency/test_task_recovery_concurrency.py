"""Real multi-connection PostgreSQL concurrency tests for Phase 7 TaskRecoveryService."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.database import create_session_factory
from app.models import (
    AdminAuditLog,
    AdminPermission,
    AdminUser,
    BotAssignment,
    GiftRound,
    GiftRoundEvent,
    GiftRoundResult,
    GroupBotConfig,
    GroupPermission,
    InvitationAttribution,
    InvitationLink,
    InvitationVisit,
    PointAccount,
    PointTransaction,
    RedPacket,
    RedPacketClaim,
    ScheduledTask,
    StaffFundAccount,
    StaffFundRecord,
    StaffMember,
    StaffRewardReview,
    StaffStatistic,
    TelegramBot,
    TelegramGroup,
    User,
    UserActivityLog,
)
from app.models.enums import (
    AdminPermissionCode,
    AdminRole,
    AssignmentRole,
    BotType,
    GroupPermissionCode,
    GroupRoleName,
    PacketStatus,
    PacketType,
    PermissionEffect,
    RoundStatus,
    ScheduledTaskStatus,
    ScheduledTaskType,
)
from app.repositories.statistics_repository import StatisticsRepository
from app.services.claim_service import ClaimService
from app.services.packet_service import PacketService
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.staff_fund_service import StaffFundService
from app.services.staff_service import StaffService
from app.services.task_recovery_service import TaskRecoveryService


class _NoopPublisher:
    async def send_group_packet_message(self, **_: object) -> int:
        return 8801

    async def edit_group_packet_message(self, **_: object) -> bool:
        return True


async def _cleanup(
    sf: async_sessionmaker[AsyncSession],
    *,
    group_ids: list[int],
    bot_ids: list[int],
    staff_ids: list[int],
    user_ids: list[int],
) -> None:
    async with sf() as s:
        pkt_ids = (
            list(
                (await s.execute(select(RedPacket.id).where(RedPacket.group_id.in_(group_ids))))
                .scalars()
                .all()
            )
            if group_ids
            else []
        )
        rnd_ids = (
            list(
                (await s.execute(select(GiftRound.id).where(GiftRound.group_id.in_(group_ids))))
                .scalars()
                .all()
            )
            if group_ids
            else []
        )
        if rnd_ids:
            await s.execute(
                delete(ScheduledTask).where(
                    ScheduledTask.reference_id.in_(rnd_ids),
                    ScheduledTask.task_type.in_(
                        [
                            ScheduledTaskType.ROUND_EXPIRE.value,
                            ScheduledTaskType.NEXT_ROUND_OFFER_EXPIRE.value,
                            ScheduledTaskType.ROUND_RECOVERY.value,
                        ]
                    ),
                )
            )
            await s.execute(delete(GiftRoundResult).where(GiftRoundResult.round_id.in_(rnd_ids)))
            await s.execute(delete(GiftRoundEvent).where(GiftRoundEvent.round_id.in_(rnd_ids)))
            await s.execute(
                update(GiftRound)
                .where(GiftRound.id.in_(rnd_ids))
                .values(parent_round_id=None, next_round_id=None)
            )
        if pkt_ids:
            await s.execute(
                delete(ScheduledTask).where(
                    ScheduledTask.reference_id.in_(pkt_ids),
                    ScheduledTask.task_type.in_(
                        [
                            ScheduledTaskType.PACKET_SCHEDULED_PUBLISH.value,
                            ScheduledTaskType.PACKET_PUBLISH_RETRY.value,
                            ScheduledTaskType.PACKET_EXPIRE.value,
                        ]
                    ),
                )
            )
            await s.execute(delete(RedPacketClaim).where(RedPacketClaim.packet_id.in_(pkt_ids)))
        if rnd_ids:
            await s.execute(delete(GiftRound).where(GiftRound.id.in_(rnd_ids)))
        if pkt_ids:
            await s.execute(delete(RedPacket).where(RedPacket.id.in_(pkt_ids)))
        assign_ids: list[int] = []
        link_ids: list[int] = []
        fund_acc_ids: list[int] = []
        if staff_ids:
            assign_ids.extend(
                (
                    await s.execute(
                        select(BotAssignment.id).where(BotAssignment.staff_id.in_(staff_ids))
                    )
                )
                .scalars()
                .all()
            )
            fund_acc_ids.extend(
                (
                    await s.execute(
                        select(StaffFundAccount.id).where(StaffFundAccount.staff_id.in_(staff_ids))
                    )
                )
                .scalars()
                .all()
            )
            link_ids.extend(
                (
                    await s.execute(
                        select(InvitationLink.id).where(InvitationLink.staff_id.in_(staff_ids))
                    )
                )
                .scalars()
                .all()
            )
        if bot_ids:
            assign_ids.extend(
                (
                    await s.execute(
                        select(BotAssignment.id).where(BotAssignment.bot_id.in_(bot_ids))
                    )
                )
                .scalars()
                .all()
            )
            link_ids.extend(
                (
                    await s.execute(
                        select(InvitationLink.id).where(InvitationLink.bot_id.in_(bot_ids))
                    )
                )
                .scalars()
                .all()
            )
        if group_ids:
            link_ids.extend(
                (
                    await s.execute(
                        select(InvitationLink.id).where(InvitationLink.group_id.in_(group_ids))
                    )
                )
                .scalars()
                .all()
            )
        assign_ids = list(set(assign_ids))
        link_ids = list(set(link_ids))
        if link_ids:
            await s.execute(
                delete(InvitationVisit).where(InvitationVisit.invite_link_id.in_(link_ids))
            )
            await s.execute(
                delete(InvitationAttribution).where(
                    InvitationAttribution.source_invite_id.in_(link_ids)
                )
            )
        if user_ids:
            await s.execute(
                delete(InvitationAttribution).where(InvitationAttribution.user_id.in_(user_ids))
            )
        if staff_ids:
            await s.execute(delete(InvitationVisit).where(InvitationVisit.staff_id.in_(staff_ids)))
            await s.execute(delete(StaffStatistic).where(StaffStatistic.staff_id.in_(staff_ids)))
            await s.execute(
                delete(StaffRewardReview).where(StaffRewardReview.staff_id.in_(staff_ids))
            )
        if group_ids:
            await s.execute(delete(InvitationVisit).where(InvitationVisit.group_id.in_(group_ids)))
            await s.execute(delete(StaffStatistic).where(StaffStatistic.group_id.in_(group_ids)))
        if link_ids:
            await s.execute(delete(InvitationLink).where(InvitationLink.id.in_(link_ids)))
        if assign_ids:
            await s.execute(delete(BotAssignment).where(BotAssignment.id.in_(assign_ids)))
        if staff_ids:
            await s.execute(delete(StaffFundRecord).where(StaffFundRecord.staff_id.in_(staff_ids)))
            await s.execute(delete(StaffFundAccount).where(StaffFundAccount.staff_id.in_(staff_ids)))
            await s.execute(delete(StaffMember).where(StaffMember.id.in_(staff_ids)))
        if group_ids:
            await s.execute(delete(GroupPermission).where(GroupPermission.group_id.in_(group_ids)))
            await s.execute(delete(GroupBotConfig).where(GroupBotConfig.group_id.in_(group_ids)))
            await s.execute(delete(TelegramGroup).where(TelegramGroup.id.in_(group_ids)))
        if bot_ids:
            await s.execute(delete(TelegramBot).where(TelegramBot.id.in_(bot_ids)))

        clauses = []
        if user_ids:
            clauses.append(AdminAuditLog.operator_id.in_(user_ids))
        if group_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type.in_(
                        ["telegram_group", "group_bot_config", "group_permission"]
                    ),
                    AdminAuditLog.target_id.in_([str(i) for i in group_ids]),
                )
            )
        if bot_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type == "telegram_bot",
                    AdminAuditLog.target_id.in_([str(i) for i in bot_ids]),
                )
            )
        if staff_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type == "staff_member",
                    AdminAuditLog.target_id.in_([str(i) for i in staff_ids]),
                )
            )
        if fund_acc_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type == "staff_fund_account",
                    AdminAuditLog.target_id.in_([str(i) for i in fund_acc_ids]),
                )
            )
        if assign_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type == "bot_assignment",
                    AdminAuditLog.target_id.in_([str(i) for i in assign_ids]),
                )
            )
        if link_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type == "invitation_link",
                    AdminAuditLog.target_id.in_([str(i) for i in link_ids]),
                )
            )
        if pkt_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type == "red_packet",
                    AdminAuditLog.target_id.in_([str(i) for i in pkt_ids]),
                )
            )
        if rnd_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type == "gift_round",
                    AdminAuditLog.target_id.in_([str(i) for i in rnd_ids]),
                )
            )
        if clauses:
            await s.execute(delete(AdminAuditLog).where(or_(*clauses)))
        if user_ids:
            await s.execute(delete(UserActivityLog).where(UserActivityLog.user_id.in_(user_ids)))
            await s.execute(delete(AdminPermission).where(AdminPermission.user_id.in_(user_ids)))
            await s.execute(delete(AdminUser).where(AdminUser.user_id.in_(user_ids)))
            await s.execute(delete(PointTransaction).where(PointTransaction.user_id.in_(user_ids)))
            await s.execute(delete(PointAccount).where(PointAccount.user_id.in_(user_ids)))
            await s.execute(delete(User).where(User.id.in_(user_ids)))
        await s.commit()


@pytest.mark.asyncio
async def test_concurrent_recovery_sweeps_are_idempotent_and_consistent(
    db_engine: AsyncEngine,
) -> None:
    sf = create_session_factory(db_engine)
    user_ids: list[int] = []
    staff_ids: list[int] = []
    bot_ids: list[int] = []
    group_ids: list[int] = []

    try:
        now = datetime.now(UTC)
        async with sf() as s:
            admin = User(telegram_user_id=9900001, first_name="恢复管理员")
            su = User(telegram_user_id=9900002, first_name="恢复员工")
            u1 = User(telegram_user_id=9900003, first_name="恢复用户")
            s.add_all([admin, su, u1])
            await s.flush()
            for u in [admin, su, u1]:
                user_ids.append(u.id)
                s.add(PointAccount(user_id=u.id))
            s.add(AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value))

            bot = TelegramBot(
                bot_type=BotType.GROUP_INTERACTION.value,
                bot_username="p7_conc_bot",
                bot_name="P7Conc",
                telegram_bot_id=720001,
                encrypted_token="enc_placeholder_p7_conc_1",
                webhook_secret="sec_p7_conc_1",
            )
            s.add(bot)
            await s.flush()
            bot_ids.append(bot.id)
            grp = TelegramGroup(
                telegram_chat_id=-100990001, group_name="恢复并发群", interaction_bot_id=bot.id
            )
            s.add(grp)
            await s.flush()
            group_ids.append(grp.id)
            s.add(
                GroupBotConfig(
                    group_id=grp.id,
                    enable_normal_packet=True,
                    enable_welfare_packet=True,
                    enable_gift_round=True,
                    participation_balance_threshold=Decimal("0.00"),
                )
            )
            await s.commit()

            perm = PermissionService(s)
            await perm.set_admin_permission(
                permission_code=AdminPermissionCode.POINT_GRANT,
                effect=PermissionEffect.ALLOW,
                user_id=admin.id,
                operator_id=admin.id,
            )
            await perm.set_group_permission(
                group_id=grp.id,
                role_name=GroupRoleName.ADMIN,
                permission_code=GroupPermissionCode.WELFARE_PACKET_CREATE,
                effect=PermissionEffect.ALLOW,
                operator_id=admin.id,
            )
            await perm.set_group_permission(
                group_id=grp.id,
                role_name=GroupRoleName.STAFF,
                permission_code=GroupPermissionCode.PACKET_CREATE,
                effect=PermissionEffect.ALLOW,
                operator_id=admin.id,
            )
            st = await StaffService(s).add_staff(operator_id=admin.id, user_id=su.id)
            staff_ids.append(st.id)
            await StaffService(s).assign_bot_staff(
                bot_id=bot.id, staff_id=st.id, assignment_role=AssignmentRole.PRIMARY, operator_id=admin.id
            )
            await StaffFundService(s).allocate_funds(
                staff_id=st.id,
                amount="300.00",
                operator_id=admin.id,
                reason="并发初始资金",
                idempotency_key="p7_conc_staff_init",
            )
            ps = PointService(s)
            await ps.admin_grant_points(
                operator_id=admin.id,
                user_id=admin.id,
                amount="300.00",
                reason="并发福利资金",
                idempotency_key="p7_conc_admin_init",
            )
            await ps.admin_grant_points(
                operator_id=admin.id,
                user_id=u1.id,
                amount="200.00",
                reason="并发用户资金",
                idempotency_key="p7_conc_u1_init",
            )

            pkt_svc = PacketService(s, publisher=_NoopPublisher())
            # 1. Stale scheduled welfare packet publish
            sch = await pkt_svc.create_packet(
                creator_user_id=admin.id,
                group_id=grp.id,
                packet_type=PacketType.WELFARE,
                total_points="25.00",
                total_count=2,
                scheduled_at=now + timedelta(minutes=10),
                idempotency_key="p7_conc_sch_wp",
                auto_publish=False,
            )
            await s.execute(
                update(ScheduledTask)
                .where(
                    ScheduledTask.task_type == ScheduledTaskType.PACKET_SCHEDULED_PUBLISH.value,
                    ScheduledTask.reference_id == sch.id,
                )
                .values(
                    task_status=ScheduledTaskStatus.RUNNING.value,
                    scheduled_at=now - timedelta(minutes=5),
                    locked_by="dead-node",
                    locked_at=now - timedelta(minutes=5),
                )
            )
            # 2. Overdue non-round welfare packet expire
            overdue = await pkt_svc.create_packet(
                creator_user_id=admin.id,
                group_id=grp.id,
                packet_type=PacketType.WELFARE,
                total_points="15.00",
                total_count=1,
                expire_minutes=1,
                idempotency_key="p7_conc_overdue_wp",
                auto_publish=True,
            )
            await s.execute(
                update(RedPacket)
                .where(RedPacket.id == overdue.id)
                .values(expires_at=now - timedelta(minutes=5))
            )
            # 3. Stranded BEST_LOCKED gift round
            rp = await pkt_svc.create_packet(
                creator_user_id=su.id,
                group_id=grp.id,
                packet_type=PacketType.NORMAL,
                total_points="40.00",
                total_count=2,
                idempotency_key="p7_conc_round_locked",
                bot_id=bot.id,
                auto_publish=True,
            )
            await ClaimService(s, publisher=_NoopPublisher(), offer_notifier=None).claim_packet(
                packet_id=rp.id, claimer_user_id=u1.id, idempotency_key="p7_conc_claim_u1"
            )
            rnd = (
                await s.execute(select(GiftRound).where(GiftRound.packet_id == rp.id))
            ).scalar_one()
            rnd.round_status = RoundStatus.BEST_LOCKED.value
            rnd.locked_by_user_id = su.id
            await s.commit()
            sch_id, overdue_id, rnd_id = sch.id, overdue.id, rnd.id

        svc = TaskRecoveryService(session_factory=sf, publisher=_NoopPublisher())
        results = await asyncio.gather(
            *[svc.run_recovery_sweep(now=now, worker_id=f"conc-worker-{i}") for i in range(5)],
            return_exceptions=True,
        )
        assert all(not isinstance(r, BaseException) for r in results)

        async with sf() as s:
            assert (await s.get(RedPacket, sch_id)).status == PacketStatus.ACTIVE.value  # type: ignore[union-attr]
            assert (await s.get(RedPacket, overdue_id)).status == PacketStatus.REFUNDED.value  # type: ignore[union-attr]
            assert (await s.get(GiftRound, rnd_id)).round_status == RoundStatus.SUCCESS.value  # type: ignore[union-attr]

            # Exact zero-duplicate refunds / ledger consistency
            rec = await StatisticsRepository(s).run_ledger_reconciliation(now=now)
            assert rec.is_consistent is True
            assert rec.issues == []
    finally:
        await _cleanup(
            sf, group_ids=group_ids, bot_ids=bot_ids, staff_ids=staff_ids, user_ids=user_ids
        )
