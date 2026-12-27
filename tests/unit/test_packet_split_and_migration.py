"""Unit tests for fair integer-cent random splitting and legacy create-flag migration."""

from decimal import Decimal
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ValidationError
from app.models import (
    AdminAuditLog,
    AdminUser,
    BotAssignment,
    StaffMember,
    TelegramBot,
    TelegramGroup,
    User,
)
from app.models.enums import (
    AdminRole,
    AssignmentRole,
    BotType,
    GroupPermissionCode,
    GroupRoleName,
    PermissionEffect,
)
from app.services.permission_service import PermissionService
from app.utils.packet_split import compute_next_random_share, validate_packet_share_bounds
from app.utils.permission_migration import LegacyGroupCreateFlags, migrate_legacy_create_flags


class TestPacketSplit:
    @pytest.mark.parametrize(
        ("total", "count"),
        [
            (Decimal("10.55"), 7),
            (Decimal("100.00"), 20),
            (Decimal("0.03"), 3),
            (Decimal("1.00"), 1),
            (Decimal("0.10"), 10),
        ],
    )
    def test_500_random_splits_exact_sum_and_min_share(
        self, total: Decimal, count: int
    ) -> None:
        validate_packet_share_bounds(total, count)
        for _ in range(100):
            remaining = total
            shares: list[Decimal] = []
            for left in range(count, 0, -1):
                share = compute_next_random_share(remaining, left)
                assert isinstance(share, Decimal)
                assert share >= Decimal("0.01")
                assert share.as_tuple().exponent == -2
                shares.append(share)
                remaining = (remaining - share).quantize(Decimal("0.01"))
            assert remaining == Decimal("0.00")
            assert sum(shares) == total

    def test_invalid_bounds_rejected(self) -> None:
        with pytest.raises(ValidationError):
            validate_packet_share_bounds(Decimal("0.09"), 10)
        with pytest.raises(ValidationError):
            validate_packet_share_bounds(Decimal("1.00"), 0)
        with pytest.raises(ValidationError):
            compute_next_random_share(Decimal("0.02"), 3)
        with pytest.raises(ValidationError):
            compute_next_random_share(Decimal("1.234"), 2)


async def test_legacy_create_flags_migration_consistency_and_audit(
    db_session: AsyncSession,
) -> None:
    admin = User(telegram_user_id=940001, first_name="MigAdmin")
    staff_u = User(telegram_user_id=940002, first_name="MigStaff")
    regular = User(telegram_user_id=940003, first_name="MigUser")
    db_session.add_all([admin, staff_u, regular])
    await db_session.flush()
    db_session.add(AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value))
    staff = StaffMember(user_id=staff_u.id)
    db_session.add(staff)
    bot = TelegramBot(
        telegram_bot_id=940100,
        bot_name="MigBot",
        bot_username="mig_bot",
        bot_type=BotType.GROUP_INTERACTION.value,
        encrypted_token="enc",
    )
    db_session.add(bot)
    await db_session.flush()
    grp = TelegramGroup(
        telegram_chat_id=-100940100,
        group_name="MigGroup",
        interaction_bot_id=bot.id,
    )
    db_session.add(grp)
    await db_session.flush()
    db_session.add(
        BotAssignment(
            bot_id=bot.id,
            staff_id=staff.id,
            assignment_role=AssignmentRole.PRIMARY.value,
        )
    )
    await db_session.flush()

    applied = await migrate_legacy_create_flags(
        db_session,
        group_id=grp.id,
        flags=LegacyGroupCreateFlags(
            allow_user_create=False,
            allow_staff_create=True,
            allow_admin_create=True,
        ),
        operator_id=admin.id,
    )
    assert applied == {
        GroupRoleName.USER: PermissionEffect.DENY,
        GroupRoleName.STAFF: PermissionEffect.ALLOW,
        GroupRoleName.ADMIN: PermissionEffect.ALLOW,
    }

    perm = PermissionService(db_session)
    assert not await perm.check_group_permission(
        grp.id, regular.id, GroupPermissionCode.PACKET_CREATE
    )
    assert await perm.check_group_permission(
        grp.id, staff_u.id, GroupPermissionCode.PACKET_CREATE
    )
    assert await perm.check_group_permission(
        grp.id, admin.id, GroupPermissionCode.PACKET_CREATE
    )

    audits = list(
        (
            await db_session.execute(
                select(AdminAuditLog).where(
                    AdminAuditLog.operator_id == admin.id,
                    AdminAuditLog.action_type == "GROUP_PERMISSION_SET",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(audits) == 3
    assert all(
        (a.source_info or {}).get("migration") == "legacy_group_bot_configs_create_flags"
        for a in audits
    )
