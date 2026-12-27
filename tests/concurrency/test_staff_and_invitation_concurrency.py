"""Real multi-connection PostgreSQL concurrency tests for Phase 6 staff and invitations."""

import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.database import create_session_factory
from app.core.exceptions import ConflictError, InsufficientBalanceError
from app.models import (
    AdminAuditLog,
    AdminUser,
    BotAssignment,
    GroupBotConfig,
    InvitationAttribution,
    InvitationLink,
    InvitationVisit,
    PointAccount,
    StaffFundAccount,
    StaffFundRecord,
    StaffMember,
    TelegramBot,
    TelegramGroup,
    User,
)
from app.models.enums import AdminRole, AssignmentRole, BotType
from app.services.invitation_service import InvitationService
from app.services.staff_fund_service import StaffFundService
from app.services.staff_service import StaffService


async def _cleanup_conc(
    sf: async_sessionmaker[AsyncSession],
    *,
    group_ids: list[int],
    bot_ids: list[int],
    staff_ids: list[int],
    user_ids: list[int],
    visitor_tg_ids: list[int] | None = None,
) -> None:
    async with sf() as s:
        if visitor_tg_ids:
            extra_uids = list(
                (await s.execute(select(User.id).where(User.telegram_user_id.in_(visitor_tg_ids))))
                .scalars()
                .all()
            )
            user_ids = list({*user_ids, *extra_uids})
        link_ids = (
            list(
                (
                    await s.execute(
                        select(InvitationLink.id).where(InvitationLink.bot_id.in_(bot_ids))
                    )
                )
                .scalars()
                .all()
            )
            if bot_ids
            else []
        )
        assign_ids = (
            list(
                (
                    await s.execute(
                        select(BotAssignment.id).where(BotAssignment.bot_id.in_(bot_ids))
                    )
                )
                .scalars()
                .all()
            )
            if bot_ids
            else []
        )
        fund_acc_ids = (
            list(
                (
                    await s.execute(
                        select(StaffFundAccount.id).where(StaffFundAccount.staff_id.in_(staff_ids))
                    )
                )
                .scalars()
                .all()
            )
            if staff_ids
            else []
        )
        attr_ids = (
            list(
                (
                    await s.execute(
                        select(InvitationAttribution.id).where(
                            InvitationAttribution.source_invite_id.in_(link_ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            if link_ids
            else []
        )
        if link_ids:
            await s.execute(delete(InvitationVisit).where(InvitationVisit.invite_link_id.in_(link_ids)))
            await s.execute(
                delete(InvitationAttribution).where(InvitationAttribution.source_invite_id.in_(link_ids))
            )
        if user_ids:
            await s.execute(delete(InvitationAttribution).where(InvitationAttribution.user_id.in_(user_ids)))
        if link_ids:
            await s.execute(delete(InvitationLink).where(InvitationLink.id.in_(link_ids)))
        if assign_ids:
            await s.execute(delete(BotAssignment).where(BotAssignment.id.in_(assign_ids)))
        if staff_ids:
            await s.execute(delete(StaffFundRecord).where(StaffFundRecord.staff_id.in_(staff_ids)))
            await s.execute(delete(StaffFundAccount).where(StaffFundAccount.staff_id.in_(staff_ids)))
            await s.execute(delete(StaffMember).where(StaffMember.id.in_(staff_ids)))
        if group_ids:
            await s.execute(delete(GroupBotConfig).where(GroupBotConfig.group_id.in_(group_ids)))
            await s.execute(delete(TelegramGroup).where(TelegramGroup.id.in_(group_ids)))
        if bot_ids:
            await s.execute(delete(TelegramBot).where(TelegramBot.id.in_(bot_ids)))

        clauses = []
        if user_ids:
            clauses.append(AdminAuditLog.operator_id.in_(user_ids))
        if staff_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type == "staff_member",
                    AdminAuditLog.target_id.in_([str(i) for i in staff_ids]),
                )
            )
        if assign_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type == "bot_assignment",
                    AdminAuditLog.target_id.in_([str(i) for i in assign_ids]),
                )
            )
        if fund_acc_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type == "staff_fund_account",
                    AdminAuditLog.target_id.in_([str(i) for i in fund_acc_ids]),
                )
            )
        if attr_ids:
            clauses.append(
                and_(
                    AdminAuditLog.target_type == "invitation_attribution",
                    AdminAuditLog.target_id.in_([str(i) for i in attr_ids]),
                )
            )
        if clauses:
            await s.execute(delete(AdminAuditLog).where(or_(*clauses)))
        if user_ids:
            await s.execute(delete(AdminUser).where(AdminUser.user_id.in_(user_ids)))
            await s.execute(delete(PointAccount).where(PointAccount.user_id.in_(user_ids)))
            await s.execute(delete(User).where(User.id.in_(user_ids)))
        await s.commit()


@pytest.mark.asyncio
async def test_concurrent_assistant_and_primary_assignment_caps(db_engine: AsyncEngine) -> None:
    sf = create_session_factory(db_engine)
    user_ids: list[int] = []
    staff_ids: list[int] = []
    bot_ids: list[int] = []
    group_ids: list[int] = []

    try:
        async with sf() as s:
            admin = User(telegram_user_id=9700001, first_name="并发管理员")
            s.add(admin)
            await s.flush()
            user_ids.append(admin.id)
            s.add(PointAccount(user_id=admin.id))
            s.add(AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value))

            bot = TelegramBot(
                bot_type=BotType.GROUP_INTERACTION.value,
                bot_username="p6_conc_bot",
                bot_name="P6Conc",
                telegram_bot_id=620001,
                encrypted_token="enc_placeholder_p6_conc_1",
                webhook_secret="sec_p6_conc_1",
            )
            s.add(bot)
            await s.flush()
            bot_ids.append(bot.id)

            grp = TelegramGroup(
                telegram_chat_id=-100970001, group_name="并发群", interaction_bot_id=bot.id
            )
            s.add(grp)
            await s.flush()
            group_ids.append(grp.id)
            s.add(GroupBotConfig(group_id=grp.id))

            svc = StaffService(s)
            candidate_staff_ids: list[int] = []
            for i in range(15):
                u = User(telegram_user_id=9700100 + i, first_name=f"并发员工{i}")
                s.add(u)
                await s.flush()
                user_ids.append(u.id)
                s.add(PointAccount(user_id=u.id))
                st = StaffMember(user_id=u.id)
                s.add(st)
                await s.flush()
                staff_ids.append(st.id)
                s.add(StaffFundAccount(staff_id=st.id))
                candidate_staff_ids.append(st.id)
            await s.commit()
            admin_id = admin.id
            bot_id = bot.id

        # 5 concurrent PRIMARY -> strictly 1 succeeds
        async def _try_primary(sid: int) -> object:
            async with sf() as s:
                return await StaffService(s).assign_bot_staff(
                    bot_id=bot_id,
                    staff_id=sid,
                    assignment_role=AssignmentRole.PRIMARY,
                    operator_id=admin_id,
                )

        pri_results = await asyncio.gather(
            *[_try_primary(sid) for sid in candidate_staff_ids[:5]],
            return_exceptions=True,
        )
        assert sum(1 for r in pri_results if not isinstance(r, BaseException)) == 1
        assert sum(1 for r in pri_results if isinstance(r, ConflictError)) == 4

        # 10 concurrent ASSISTANT -> strictly 5 succeed (max_assistants_per_bot=5)
        async def _try_assistant(sid: int) -> object:
            async with sf() as s:
                return await StaffService(s).assign_bot_staff(
                    bot_id=bot_id,
                    staff_id=sid,
                    assignment_role=AssignmentRole.ASSISTANT,
                    operator_id=admin_id,
                )

        asst_results = await asyncio.gather(
            *[_try_assistant(sid) for sid in candidate_staff_ids[5:]],
            return_exceptions=True,
        )
        assert sum(1 for r in asst_results if not isinstance(r, BaseException)) == 5
        assert sum(1 for r in asst_results if isinstance(r, ConflictError)) == 5
    finally:
        await _cleanup_conc(sf, group_ids=group_ids, bot_ids=bot_ids, staff_ids=staff_ids, user_ids=user_ids)


@pytest.mark.asyncio
async def test_concurrent_first_touch_attribution_immutable(db_engine: AsyncEngine) -> None:
    sf = create_session_factory(db_engine)
    user_ids: list[int] = []
    staff_ids: list[int] = []
    bot_ids: list[int] = []
    group_ids: list[int] = []
    visitor_tg_id = 9709999

    try:
        async with sf() as s:
            admin = User(telegram_user_id=9700002, first_name="归属管理员")
            u1 = User(telegram_user_id=9700003, first_name="归属甲")
            u2 = User(telegram_user_id=9700004, first_name="归属乙")
            s.add_all([admin, u1, u2])
            await s.flush()
            for u in [admin, u1, u2]:
                user_ids.append(u.id)
                s.add(PointAccount(user_id=u.id))
            s.add(AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value))

            bot = TelegramBot(
                bot_type=BotType.GROUP_INTERACTION.value,
                bot_username="p6_attr_bot",
                bot_name="P6Attr",
                telegram_bot_id=620002,
                encrypted_token="enc_placeholder_p6_conc_2",
                webhook_secret="sec_p6_conc_2",
            )
            s.add(bot)
            await s.flush()
            bot_ids.append(bot.id)
            grp = TelegramGroup(
                telegram_chat_id=-100970002, group_name="归属群", interaction_bot_id=bot.id
            )
            s.add(grp)
            await s.flush()
            group_ids.append(grp.id)
            s.add(GroupBotConfig(group_id=grp.id))
            await s.commit()

            svc = StaffService(s)
            st1 = await svc.add_staff(operator_id=admin.id, user_id=u1.id)
            st2 = await svc.add_staff(operator_id=admin.id, user_id=u2.id)
            staff_ids.extend([st1.id, st2.id])
            await svc.assign_bot_staff(
                bot_id=bot.id, staff_id=st1.id, assignment_role=AssignmentRole.PRIMARY, operator_id=admin.id
            )
            await svc.assign_bot_staff(
                bot_id=bot.id, staff_id=st2.id, assignment_role=AssignmentRole.ASSISTANT, operator_id=admin.id
            )
            inv_svc = InvitationService(s)
            l1 = await inv_svc.get_or_create_primary_link(
                staff_id=st1.id, bot_id=bot.id, group_id=grp.id, actor_user_id=admin.id
            )
            l2 = await inv_svc.get_or_create_primary_link(
                staff_id=st2.id, bot_id=bot.id, group_id=grp.id, actor_user_id=admin.id
            )
            code1, code2, bot_id = l1.invite_code, l2.invite_code, bot.id

        async def _visit(code: str) -> object:
            async with sf() as s:
                return await InvitationService(s).record_visit(
                    invite_code=code,
                    telegram_user_id=visitor_tg_id,
                    first_name="并发新人",
                    bot_id=bot_id,
                )

        codes = [code1 if i % 2 == 0 else code2 for i in range(10)]
        results = await asyncio.gather(*[_visit(c) for c in codes], return_exceptions=True)
        assert all(not isinstance(r, BaseException) for r in results)

        async with sf() as s:
            visits_count = (
                await s.execute(
                    select(func.count(InvitationVisit.id)).where(
                        InvitationVisit.visitor_telegram_user_id == visitor_tg_id
                    )
                )
            ).scalar_one()
            visitor_users = (
                await s.execute(select(User).where(User.telegram_user_id == visitor_tg_id))
            ).scalars().all()
            assert visits_count == 10
            assert len(visitor_users) == 1
            attrs = (
                await s.execute(
                    select(InvitationAttribution).where(
                        InvitationAttribution.user_id == visitor_users[0].id
                    )
                )
            ).scalars().all()
            assert len(attrs) == 1
        assert sum(1 for r in results if r.is_new_attribution) == 1  # type: ignore[union-attr]
        assert {r.attributed_staff_id for r in results} == {attrs[0].staff_id}  # type: ignore[union-attr]
    finally:
        await _cleanup_conc(
            sf,
            group_ids=group_ids,
            bot_ids=bot_ids,
            staff_ids=staff_ids,
            user_ids=user_ids,
            visitor_tg_ids=[visitor_tg_id],
        )


@pytest.mark.asyncio
async def test_concurrent_reclaim_vs_allocate_consistency(db_engine: AsyncEngine) -> None:
    sf = create_session_factory(db_engine)
    user_ids: list[int] = []
    staff_ids: list[int] = []

    try:
        async with sf() as s:
            admin = User(telegram_user_id=9700005, first_name="资金管理员")
            su = User(telegram_user_id=9700006, first_name="资金员工")
            s.add_all([admin, su])
            await s.flush()
            for u in [admin, su]:
                user_ids.append(u.id)
                s.add(PointAccount(user_id=u.id))
            s.add(AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value))
            await s.commit()

            st = await StaffService(s).add_staff(operator_id=admin.id, user_id=su.id)
            staff_ids.append(st.id)
            await StaffFundService(s).allocate_funds(
                staff_id=st.id,
                amount="100.00",
                operator_id=admin.id,
                reason="初始本金",
                idempotency_key="p6_conc_init",
            )
            admin_id, st_id = admin.id, st.id

        async def _reclaim(idx: int) -> object:
            async with sf() as s:
                return await StaffFundService(s).reclaim_funds(
                    staff_id=st_id,
                    amount="40.00",
                    operator_id=admin_id,
                    reason=f"并发回收{idx}",
                    idempotency_key=f"p6_conc_reclaim_{idx}",
                )

        async def _allocate(idx: int) -> object:
            async with sf() as s:
                return await StaffFundService(s).allocate_funds(
                    staff_id=st_id,
                    amount="10.00",
                    operator_id=admin_id,
                    reason=f"并发划拨{idx}",
                    idempotency_key=f"p6_conc_alloc_{idx}",
                )

        results = await asyncio.gather(
            *[_reclaim(i) for i in range(5)],
            *[_allocate(i) for i in range(3)],
            return_exceptions=True,
        )
        for r in results:
            if isinstance(r, BaseException):
                assert isinstance(r, InsufficientBalanceError)

        async with sf() as s:
            acc = (
                await s.execute(select(StaffFundAccount).where(StaffFundAccount.staff_id == st_id))
            ).scalar_one()
            ledger_sum = (
                await s.execute(
                    select(func.sum(StaffFundRecord.amount)).where(StaffFundRecord.staff_id == st_id)
                )
            ).scalar_one()
            assert Decimal(acc.available_balance) >= Decimal("0.00")
            assert Decimal(acc.available_balance) == Decimal(ledger_sum)
    finally:
        await _cleanup_conc(sf, group_ids=[], bot_ids=[], staff_ids=staff_ids, user_ids=user_ids)
