"""Real multi-connection PostgreSQL concurrency tests for point locking and user upsert."""

import asyncio
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.database import create_session_factory
from app.core.exceptions import InsufficientBalanceError
from app.models import (
    AdminAuditLog,
    AdminPermission,
    AdminUser,
    PointAccount,
    PointTransaction,
    User,
)
from app.models.enums import AdminPermissionCode, AdminRole, PermissionEffect
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.user_service import UserService


async def test_concurrent_deductions_prevent_negative_balance_and_double_deduct(
    db_engine: AsyncEngine,
) -> None:
    session_factory = create_session_factory(db_engine)
    admin_id: int | None = None
    target_id: int | None = None
    race_tg_id = 998877665
    race_user_id: int | None = None

    try:
        async with session_factory() as s:
            admin = User(telegram_user_id=990001, first_name="ConcAdmin")
            target = User(telegram_user_id=990002, first_name="ConcTarget")
            s.add_all([admin, target])
            await s.flush()
            admin_id, target_id = admin.id, target.id
            s.add_all(
                [
                    AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value),
                    PointAccount(user_id=admin.id),
                    PointAccount(user_id=target.id, available_balance=Decimal("100.00")),
                ]
            )
            await s.flush()
            await PermissionService(s).set_admin_permission(
                permission_code=AdminPermissionCode.POINT_DEDUCT,
                effect=PermissionEffect.ALLOW,
                user_id=admin.id,
                operator_id=admin.id,
            )

        # 1. 10 concurrent deductions of 25.00 against 100.00 -> exactly 4 succeed, 6 fail
        async def _deduct_distinct(idx: int) -> bool:
            async with session_factory() as s:
                try:
                    await PointService(s).admin_deduct_points(
                        operator_id=admin_id,
                        user_id=target_id,
                        amount=Decimal("25.00"),
                        reason=f"并发扣除 #{idx}",
                        idempotency_key=f"conc-deduct-distinct-{idx}",
                    )
                    return True
                except InsufficientBalanceError:
                    return False

        outcomes = await asyncio.gather(*[_deduct_distinct(i) for i in range(10)])
        assert outcomes.count(True) == 4
        assert outcomes.count(False) == 6

        async with session_factory() as s:
            acct = (
                await s.execute(select(PointAccount).where(PointAccount.user_id == target_id))
            ).scalar_one()
            assert acct.available_balance == Decimal("0.00")
            tx_sum = (
                await s.execute(
                    select(func.sum(PointTransaction.amount)).where(
                        PointTransaction.user_id == target_id
                    )
                )
            ).scalar_one()
            tx_count = int(
                (
                    await s.execute(
                        select(func.count(PointTransaction.id)).where(
                            PointTransaction.user_id == target_id
                        )
                    )
                ).scalar_one()
            )
            assert tx_count == 4
            assert Decimal(tx_sum) == Decimal("-100.00")

            # Top back up to 100.00 for same-idempotency-key race
            acct.available_balance = Decimal("100.00")
            await s.commit()

        # 2. 10 concurrent deductions with SAME idempotency_key (30.00) -> deducted once only
        async def _deduct_same_key() -> bool:
            async with session_factory() as s:
                res = await PointService(s).admin_deduct_points(
                    operator_id=admin_id,
                    user_id=target_id,
                    amount=Decimal("30.00"),
                    reason="并发重复确认",
                    idempotency_key="conc-deduct-same-key",
                )
                return res.is_duplicate

        dup_flags = await asyncio.gather(*[_deduct_same_key() for _ in range(10)])
        assert dup_flags.count(False) == 1
        assert dup_flags.count(True) == 9

        async with session_factory() as s:
            acct = (
                await s.execute(select(PointAccount).where(PointAccount.user_id == target_id))
            ).scalar_one()
            assert acct.available_balance == Decimal("70.00")
            same_key_tx_count = int(
                (
                    await s.execute(
                        select(func.count(PointTransaction.id)).where(
                            PointTransaction.idempotency_key == "conc-deduct-same-key"
                        )
                    )
                ).scalar_one()
            )
            assert same_key_tx_count == 1
            same_key_audit_count = int(
                (
                    await s.execute(
                        select(func.count(AdminAuditLog.id))
                        .join(
                            PointTransaction,
                            PointTransaction.id == AdminAuditLog.transaction_id,
                        )
                        .where(PointTransaction.idempotency_key == "conc-deduct-same-key")
                    )
                ).scalar_one()
            )
            assert same_key_audit_count == 1

        # 3. 10 concurrent identify_or_create_user for brand-new telegram_user_id -> 1 user + 1 account
        async def _identify_race(idx: int) -> int:
            async with session_factory() as s:
                user, _, _ = await UserService(s).identify_or_create_user(
                    telegram_user_id=race_tg_id,
                    first_name=f"Race{idx}",
                )
                return user.id

        returned_ids = await asyncio.gather(*[_identify_race(i) for i in range(10)])
        assert len(set(returned_ids)) == 1
        race_user_id = returned_ids[0]

        async with session_factory() as s:
            user_cnt = int(
                (
                    await s.execute(
                        select(func.count(User.id)).where(User.telegram_user_id == race_tg_id)
                    )
                ).scalar_one()
            )
            acct_cnt = int(
                (
                    await s.execute(
                        select(func.count(PointAccount.id)).where(
                            PointAccount.user_id == race_user_id
                        )
                    )
                ).scalar_one()
            )
            acct_bal = (
                await s.execute(
                    select(PointAccount.available_balance).where(
                        PointAccount.user_id == race_user_id
                    )
                )
            ).scalar_one()
            assert user_cnt == 1
            assert acct_cnt == 1
            assert acct_bal == Decimal("0.00")
    finally:
        async with session_factory() as cleanup:
            uids = [u for u in (admin_id, target_id, race_user_id) if u is not None]
            if uids:
                await cleanup.execute(
                    AdminAuditLog.__table__.delete().where(AdminAuditLog.operator_id.in_(uids))
                )
                await cleanup.execute(
                    PointTransaction.__table__.delete().where(PointTransaction.user_id.in_(uids))
                )
                await cleanup.execute(
                    AdminPermission.__table__.delete().where(AdminPermission.user_id.in_(uids))
                )
                await cleanup.execute(
                    PointAccount.__table__.delete().where(PointAccount.user_id.in_(uids))
                )
                await cleanup.execute(
                    AdminUser.__table__.delete().where(AdminUser.user_id.in_(uids))
                )
                await cleanup.execute(User.__table__.delete().where(User.id.in_(uids)))
                await cleanup.commit()
