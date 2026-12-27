"""Real multi-connection PostgreSQL concurrency tests for Phase 5 gift rounds."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import and_, delete, func, or_, select, update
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
    PointAccount,
    PointTransaction,
    RedPacket,
    RedPacketClaim,
    ScheduledTask,
    StaffFundAccount,
    StaffFundRecord,
    StaffMember,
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
    ClaimStatus,
    FundingSourceType,
    GroupPermissionCode,
    GroupRoleName,
    NextRoundStatus,
    PacketStatus,
    PacketType,
    PermissionEffect,
    RoundStatus,
    ScheduledTaskType,
)
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.round_service import RoundService
from app.services.staff_fund_service import StaffFundService


class _NoopPublisher:
    async def send_group_packet_message(self, **_: object) -> int:
        return 7777

    async def edit_group_packet_message(self, **_: object) -> bool:
        return True


async def _cleanup(
    sf: async_sessionmaker[AsyncSession],
    *,
    group_id: int | None,
    bot_id: int | None,
    staff_id: int | None,
    user_ids: list[int],
) -> None:
    async with sf() as s:
        pkt_ids: list[int] = []
        rnd_ids: list[int] = []
        if group_id is not None:
            pkt_ids = list(
                (await s.execute(select(RedPacket.id).where(RedPacket.group_id == group_id)))
                .scalars()
                .all()
            )
            rnd_ids = list(
                (await s.execute(select(GiftRound.id).where(GiftRound.group_id == group_id)))
                .scalars()
                .all()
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
            await s.execute(delete(GroupPermission).where(GroupPermission.group_id == group_id))
            await s.execute(delete(GroupBotConfig).where(GroupBotConfig.group_id == group_id))
            await s.execute(delete(TelegramGroup).where(TelegramGroup.id == group_id))
        if bot_id is not None:
            await s.execute(delete(BotAssignment).where(BotAssignment.bot_id == bot_id))
            await s.execute(delete(UserActivityLog).where(UserActivityLog.bot_id == bot_id))
            await s.execute(delete(TelegramBot).where(TelegramBot.id == bot_id))
        if staff_id is not None:
            await s.execute(delete(StaffFundRecord).where(StaffFundRecord.staff_id == staff_id))
            await s.execute(delete(StaffFundAccount).where(StaffFundAccount.staff_id == staff_id))
            await s.execute(delete(StaffMember).where(StaffMember.id == staff_id))
        if user_ids:
            await s.execute(delete(UserActivityLog).where(UserActivityLog.user_id.in_(user_ids)))
            audit_clauses = [AdminAuditLog.operator_id.in_(user_ids)]
            if pkt_ids:
                audit_clauses.append(
                    and_(
                        AdminAuditLog.target_type == "red_packet",
                        AdminAuditLog.target_id.in_([str(i) for i in pkt_ids]),
                    )
                )
            if rnd_ids:
                audit_clauses.append(
                    and_(
                        AdminAuditLog.target_type == "gift_round",
                        AdminAuditLog.target_id.in_([str(i) for i in rnd_ids]),
                    )
                )
            await s.execute(delete(AdminAuditLog).where(or_(*audit_clauses)))
            await s.execute(
                delete(AdminPermission).where(
                    or_(
                        AdminPermission.user_id.in_(user_ids),
                        AdminPermission.updated_by.in_(user_ids),
                    )
                )
            )
            await s.execute(delete(PointTransaction).where(PointTransaction.user_id.in_(user_ids)))
            await s.execute(delete(PointAccount).where(PointAccount.user_id.in_(user_ids)))
            await s.execute(delete(AdminUser).where(AdminUser.user_id.in_(user_ids)))
            await s.execute(delete(User).where(User.id.in_(user_ids)))
        await s.commit()


async def test_concurrent_round_claim_vs_deduct_lock_expire_and_confirm(
    db_engine: AsyncEngine,
) -> None:
    sf = create_session_factory(db_engine)
    group_id: int | None = None
    bot_id: int | None = None
    staff_id: int | None = None
    user_ids: list[int] = []
    now = datetime.now(UTC)

    try:
        async with sf() as s:
            admin = User(telegram_user_id=9800001, first_name="CAdmin")
            staff_u = User(telegram_user_id=9800002, first_name="CStaff")
            claimers = [User(telegram_user_id=9800010 + i, first_name=f"CU{i}") for i in range(6)]
            s.add_all([admin, staff_u, *claimers])
            await s.flush()
            user_ids = [admin.id, staff_u.id, *[u.id for u in claimers]]
            s.add_all([PointAccount(user_id=uid) for uid in user_ids])
            s.add(AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value))
            staff = StaffMember(user_id=staff_u.id)
            s.add(staff)
            await s.flush()
            staff_id = staff.id

            bot = TelegramBot(
                telegram_bot_id=9800901,
                bot_name="ConcRoundBot",
                bot_username="conc_round_bot",
                bot_type=BotType.GROUP_INTERACTION.value,
                encrypted_token="enc",
            )
            s.add(bot)
            await s.flush()
            bot_id = bot.id

            grp = TelegramGroup(
                telegram_chat_id=-1009800901,
                group_name="ConcRoundGroup",
                interaction_bot_id=bot.id,
            )
            s.add(grp)
            await s.flush()
            group_id = grp.id
            s.add(
                GroupBotConfig(
                    group_id=grp.id,
                    enable_gift_round=True,
                    participation_balance_threshold=Decimal("0.00"),
                )
            )
            s.add(
                BotAssignment(
                    bot_id=bot.id,
                    staff_id=staff.id,
                    assignment_role=AssignmentRole.PRIMARY.value,
                )
            )
            await s.commit()

            perm_svc = PermissionService(s)
            await perm_svc.set_admin_permission(
                permission_code=AdminPermissionCode.POINT_GRANT,
                effect=PermissionEffect.ALLOW,
                user_id=admin.id,
                operator_id=admin.id,
            )
            await perm_svc.set_admin_permission(
                permission_code=AdminPermissionCode.POINT_DEDUCT,
                effect=PermissionEffect.ALLOW,
                user_id=admin.id,
                operator_id=admin.id,
            )
            await perm_svc.set_group_permission(
                group_id=grp.id,
                permission_code=GroupPermissionCode.ROUND_MANAGE,
                effect=PermissionEffect.ALLOW,
                role_name=GroupRoleName.ADMIN,
                operator_id=admin.id,
            )
            fund_res = await StaffFundService(s).allocate_funds(
                staff_id=staff.id,
                operator_id=admin.id,
                amount=Decimal("1000.00"),
                idempotency_key="p5_conc_staff",
                reason="seed",
            )
            fund_account_id = fund_res.account.id

            pt = PointService(s)
            for idx, u in enumerate(claimers):
                await pt.admin_grant_points(
                    operator_id=admin.id,
                    user_id=u.id,
                    amount=Decimal("250.00") if idx == 0 else Decimal("100.00"),
                    reason="seed",
                    idempotency_key=f"p5_conc_u_{idx}",
                )

            # Packet A: balance race (claim vs deduct) on claimer[1] with 100.00
            pkt_a = RedPacket(
                packet_no="PKT-RCONC-A",
                idempotency_key="pkt-rconc-a",
                group_id=grp.id,
                bot_id=bot.id,
                telegram_chat_id=grp.telegram_chat_id,
                creator_user_id=staff_u.id,
                packet_type=PacketType.NORMAL.value,
                funding_source_type=FundingSourceType.STAFF_FUND_ACCOUNT.value,
                funding_source_id=fund_account_id,
                total_points=Decimal("100.00"),
                total_count=2,
                status=PacketStatus.ACTIVE.value,
                config_snapshot={"participation_balance_threshold": "0.00", "expire_minutes": 10},
                expires_at=now + timedelta(minutes=10),
            )
            s.add(pkt_a)
            await s.flush()
            rnd_a = GiftRound(
                round_no="RND-RCONC-A",
                packet_id=pkt_a.id,
                group_id=grp.id,
                staff_id=staff.id,
                funding_source_type=FundingSourceType.STAFF_FUND_ACCOUNT.value,
                funding_source_id=fund_account_id,
                total_amount=Decimal("100.00"),
                round_status=RoundStatus.ACTIVE.value,
                next_round_status=NextRoundStatus.NOT_AVAILABLE.value,
                started_at=now,
                expires_at=now + timedelta(minutes=10),
            )
            s.add(rnd_a)
            await s.flush()
            rnd_a_id = rnd_a.id

            # Packet B: concurrent claims + early lock (at now) + expire (at now + 10s)
            pkt_b = RedPacket(
                packet_no="PKT-RCONC-B",
                idempotency_key="pkt-rconc-b",
                group_id=grp.id,
                bot_id=bot.id,
                telegram_chat_id=grp.telegram_chat_id,
                creator_user_id=staff_u.id,
                packet_type=PacketType.NORMAL.value,
                funding_source_type=FundingSourceType.STAFF_FUND_ACCOUNT.value,
                funding_source_id=fund_account_id,
                total_points=Decimal("100.00"),
                total_count=5,
                status=PacketStatus.ACTIVE.value,
                config_snapshot={"participation_balance_threshold": "0.00", "expire_minutes": 10},
                expires_at=now + timedelta(seconds=5),
            )
            s.add(pkt_b)
            await s.flush()
            rnd_b = GiftRound(
                round_no="RND-RCONC-B",
                packet_id=pkt_b.id,
                group_id=grp.id,
                staff_id=staff.id,
                funding_source_type=FundingSourceType.STAFF_FUND_ACCOUNT.value,
                funding_source_id=fund_account_id,
                total_amount=Decimal("100.00"),
                round_status=RoundStatus.ACTIVE.value,
                next_round_status=NextRoundStatus.NOT_AVAILABLE.value,
                started_at=now - timedelta(minutes=10),
                expires_at=now + timedelta(seconds=5),
            )
            s.add(rnd_b)
            await s.flush()
            rnd_b_id = rnd_b.id

            # Packet C: ready for 5 concurrent confirm_next_round calls
            pkt_c = RedPacket(
                packet_no="PKT-RCONC-C",
                idempotency_key="pkt-rconc-c",
                group_id=grp.id,
                bot_id=bot.id,
                telegram_chat_id=grp.telegram_chat_id,
                creator_user_id=staff_u.id,
                packet_type=PacketType.NORMAL.value,
                funding_source_type=FundingSourceType.STAFF_FUND_ACCOUNT.value,
                funding_source_id=fund_account_id,
                total_points=Decimal("100.00"),
                total_count=1,
                claimed_count=1,
                claimed_points=Decimal("100.00"),
                status=PacketStatus.COMPLETED.value,
                config_snapshot={"participation_balance_threshold": "0.00", "expire_minutes": 10},
                expires_at=now + timedelta(minutes=10),
            )
            s.add(pkt_c)
            await s.flush()
            rnd_c = GiftRound(
                round_no="RND-RCONC-C",
                packet_id=pkt_c.id,
                group_id=grp.id,
                staff_id=staff.id,
                funding_source_type=FundingSourceType.STAFF_FUND_ACCOUNT.value,
                funding_source_id=fund_account_id,
                total_amount=Decimal("100.00"),
                round_status=RoundStatus.SUCCESS.value,
                next_round_status=NextRoundStatus.OFFERED.value,
                best_user_id=claimers[0].id,
                best_claim_points=Decimal("100.00"),
                next_round_offer_expires_at=now + timedelta(minutes=10),
                started_at=now - timedelta(minutes=1),
                expires_at=now + timedelta(minutes=10),
                locked_at=now,
            )
            s.add(rnd_c)
            await s.flush()
            rnd_c_id = rnd_c.id
            await s.commit()

        # 1. Balance race: claim_round (needs >= 100.00) vs admin_deduct_points (50.00)
        async def do_claim_a() -> object:
            async with sf() as s:
                return await RoundService(s).claim_round(
                    round_id=rnd_a_id,
                    claimer_user_id=claimers[1].id,
                    idempotency_key="race_a_claim",
                    now=now,
                )

        async def do_deduct_a() -> object:
            async with sf() as s:
                return await PointService(s).admin_deduct_points(
                    operator_id=admin.id,
                    user_id=claimers[1].id,
                    amount=Decimal("50.00"),
                    reason="race deduct",
                    idempotency_key="race_a_deduct",
                )

        await asyncio.gather(do_claim_a(), do_deduct_a(), return_exceptions=True)
        async with sf() as s:
            acc1 = (
                await s.execute(select(PointAccount).where(PointAccount.user_id == claimers[1].id))
            ).scalar_one()
            assert acc1.available_balance >= Decimal("0.00")
            assert acc1.frozen_balance >= Decimal("0.00")

        # 2. Concurrent claims + early lock (at now) + expire (at now + 10s) on round B
        async def do_claim_b(idx: int) -> object:
            async with sf() as s:
                return await RoundService(s).claim_round(
                    round_id=rnd_b_id,
                    claimer_user_id=claimers[idx].id,
                    idempotency_key=f"race_b_c_{idx}",
                    now=now,
                )

        async def do_lock_b() -> object:
            async with sf() as s:
                return await RoundService(s).early_lock_round(
                    round_id=rnd_b_id, actor_user_id=admin.id, now=now
                )

        async def do_expire_b() -> object:
            async with sf() as s:
                return await RoundService(s).expire_round(
                    rnd_b_id, now=now + timedelta(seconds=10)
                )

        await asyncio.gather(
            *[do_claim_b(i) for i in range(2, 6)],
            do_lock_b(),
            do_expire_b(),
            return_exceptions=True,
        )
        async with sf() as s:
            rb_final = await s.get(GiftRound, rnd_b_id)
            assert rb_final is not None
            assert rb_final.round_status in {
                RoundStatus.SUCCESS.value,
                RoundStatus.REFUNDED.value,
                RoundStatus.COMPLETED.value,
            }
            frozen_left = int(
                (
                    await s.execute(
                        select(func.count(RedPacketClaim.id)).where(
                            RedPacketClaim.round_id == rnd_b_id,
                            RedPacketClaim.claim_status == ClaimStatus.FROZEN.value,
                        )
                    )
                ).scalar_one()
            )
            assert frozen_left == 0

        # 3. 5 concurrent confirm_next_round calls (different idempotency keys!) -> strictly 1 child round created & 1 debit
        async def do_confirm_c(idx: int) -> object:
            async with sf() as s:
                return await RoundService(s, publisher=_NoopPublisher()).confirm_next_round(
                    round_id=rnd_c_id,
                    actor_user_id=claimers[0].id,
                    idempotency_key=f"race_c_conf_{idx}",
                    auto_publish=True,
                    now=now,
                )

        confirm_results = await asyncio.gather(
            *[do_confirm_c(i) for i in range(5)], return_exceptions=True
        )
        assert any(not isinstance(r, BaseException) for r in confirm_results)
        async with sf() as s:
            child_count = int(
                (
                    await s.execute(
                        select(func.count(GiftRound.id)).where(
                            GiftRound.parent_round_id == rnd_c_id
                        )
                    )
                ).scalar_one()
            )
            assert child_count == 1
            acc0 = (
                await s.execute(select(PointAccount).where(PointAccount.user_id == claimers[0].id))
            ).scalar_one()
            assert acc0.available_balance == Decimal("150.00")  # 250.00 - 100.00 strictly once!
    finally:
        await _cleanup(sf, group_id=group_id, bot_id=bot_id, staff_id=staff_id, user_ids=user_ids)
