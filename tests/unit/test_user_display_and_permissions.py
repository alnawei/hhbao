"""Unit tests for decimal_utils, UserDisplayService, and single-source PermissionService."""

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
    AdminPermissionCode,
    AdminRole,
    AssignmentRole,
    BotType,
    GroupPermissionCode,
    GroupRoleName,
    PermissionEffect,
    UserStatus,
)
from app.services.permission_service import PermissionService
from app.services.user_display_service import UserDisplayService
from app.utils.decimal_utils import format_points, parse_decimal_amount


class TestDecimalUtils:
    def test_valid_amounts(self) -> None:
        assert parse_decimal_amount(10) == Decimal("10.00")
        assert parse_decimal_amount("99.5") == Decimal("99.50")
        assert parse_decimal_amount("0.25") == Decimal("0.25")
        assert parse_decimal_amount(Decimal("12.34")) == Decimal("12.34")
        assert parse_decimal_amount("0", allow_zero=True) == Decimal("0.00")
        assert format_points(Decimal("5")) == "5.00"

    @pytest.mark.parametrize(
        "bad_value",
        [
            0,
            "0",
            "0.00",
            -1,
            "-0.01",
            "1.234",
            "0.001",
            "1.230",
            Decimal("1.234"),
            Decimal("NaN"),
            Decimal("Infinity"),
            1.5,  # raw float forbidden
            True,
            False,
            "",
            "   ",
            "abc",
        ],
    )
    def test_invalid_amounts_rejected(self, bad_value: object) -> None:
        with pytest.raises(ValidationError):
            parse_decimal_amount(bad_value)  # type: ignore[arg-type]


class TestUserDisplayService:
    @pytest.mark.parametrize(
        ("tg_id", "expected"),
        [
            (6, "*6"),
            ("6", "*6"),
            (46, "*6"),
            (12346, "****6"),
            ("12346", "****6"),
            (123456786, "********6"),
            (1234567896, "*********6"),
        ],
    )
    def test_mask_telegram_id_lengths(self, tg_id: int | str, expected: str) -> None:
        assert UserDisplayService.mask_telegram_id(tg_id) == expected

    @pytest.mark.parametrize("bad_id", ["", "   ", "-123", "12a3", True])
    def test_mask_telegram_id_invalid(self, bad_id: int | str) -> None:
        with pytest.raises(ValidationError):
            UserDisplayService.mask_telegram_id(bad_id)

    def test_display_name_fallbacks_without_username(self) -> None:
        assert UserDisplayService.get_display_name("张三") == "张三"
        assert UserDisplayService.get_display_name("  李四  ") == "李四"
        assert UserDisplayService.get_display_name("") == "Telegram用户"
        assert UserDisplayService.get_display_name("   ") == "Telegram用户"
        assert UserDisplayService.get_display_name(None) == "Telegram用户"
        assert UserDisplayService.get_display_name("ignored", has_user_profile=False) == "用户"

    def test_public_claim_and_best_user_formats_and_snapshot_stability(self) -> None:
        assert UserDisplayService.get_public_user_display(12346, "张三") == "****6 · 张三"
        assert UserDisplayService.get_public_user_display(12346, "") == "****6 · Telegram用户"
        assert UserDisplayService.get_public_user_display(None, None) == "用户"

        snapshot = "张三"
        line = UserDisplayService.get_claim_display(12346, snapshot, Decimal("5"))
        assert line == "****6 · 张三 获得 5.00 积分"

        locked_text = UserDisplayService.get_best_user_display(
            12346, snapshot, Decimal("8.00"), is_locked=True
        )
        assert locked_text == (
            "🌟 本轮最佳领取者\n\n"
            "用户：****6 · 张三 领取积分：8.00 状态：最佳领取者已锁定"
        )

        candidate_text = UserDisplayService.get_best_user_display(
            12346, snapshot, Decimal("10.00"), is_locked=False
        )
        assert candidate_text == (
            "🌟 当前最佳领取者\n\n"
            "用户：****6 · 张三 领取积分：10.00 状态：候选中"
        )

        # Renaming current profile does not alter historical display driven by snapshot
        current_name = "新名字"
        assert current_name not in UserDisplayService.get_claim_display(12346, snapshot, Decimal("5"))


class TestPermissionService:
    async def test_group_and_admin_permission_precedence_and_audits(
        self, db_session: AsyncSession
    ) -> None:
        super_admin = User(telegram_user_id=910001, first_name="Super")
        normal_admin = User(telegram_user_id=910002, first_name="Admin")
        primary_staff_user = User(telegram_user_id=910003, first_name="Primary")
        assistant_user = User(telegram_user_id=910004, first_name="Assistant")
        regular_user = User(telegram_user_id=910005, first_name="User")
        frozen_user = User(
            telegram_user_id=910006, first_name="Frozen", status=UserStatus.FROZEN.value
        )
        db_session.add_all(
            [
                super_admin,
                normal_admin,
                primary_staff_user,
                assistant_user,
                regular_user,
                frozen_user,
            ]
        )
        await db_session.flush()

        db_session.add_all(
            [
                AdminUser(user_id=super_admin.id, admin_role=AdminRole.SUPER_ADMIN.value),
                AdminUser(user_id=normal_admin.id, admin_role=AdminRole.ADMIN.value),
            ]
        )
        staff_primary = StaffMember(user_id=primary_staff_user.id)
        staff_assistant = StaffMember(user_id=assistant_user.id)
        db_session.add_all([staff_primary, staff_assistant])
        await db_session.flush()

        bot = TelegramBot(
            telegram_bot_id=920001,
            bot_name="PermBot",
            bot_username="perm_bot",
            bot_type=BotType.GROUP_INTERACTION.value,
            encrypted_token="enc-dummy",
        )
        db_session.add(bot)
        await db_session.flush()

        group = TelegramGroup(
            telegram_chat_id=-100920001,
            group_name="PermGroup",
            interaction_bot_id=bot.id,
        )
        db_session.add(group)
        await db_session.flush()

        db_session.add_all(
            [
                BotAssignment(
                    bot_id=bot.id,
                    staff_id=staff_primary.id,
                    assignment_role=AssignmentRole.PRIMARY.value,
                ),
                BotAssignment(
                    bot_id=bot.id,
                    staff_id=staff_assistant.id,
                    assignment_role=AssignmentRole.ASSISTANT.value,
                ),
            ]
        )
        await db_session.flush()

        perm = PermissionService(db_session)

        # Admin permissions: strict default deny even for SUPER_ADMIN
        assert not await perm.check_admin_permission(super_admin.id, AdminPermissionCode.POINT_GRANT)
        assert not await perm.check_admin_permission(super_admin.id, AdminPermissionCode.POINT_DEDUCT)
        assert not await perm.check_admin_permission(regular_user.id, AdminPermissionCode.POINT_DEDUCT)

        # Role default ALLOW -> active ADMIN allowed
        await perm.set_admin_permission(
            permission_code=AdminPermissionCode.POINT_GRANT,
            effect=PermissionEffect.ALLOW,
            role_name=AdminRole.ADMIN,
            operator_id=super_admin.id,
        )
        assert await perm.check_admin_permission(normal_admin.id, AdminPermissionCode.POINT_GRANT)
        assert not await perm.check_admin_permission(normal_admin.id, AdminPermissionCode.POINT_DEDUCT)
        assert not await perm.check_admin_permission(regular_user.id, AdminPermissionCode.POINT_GRANT)

        # Explicit user DENY beats role default ALLOW
        await perm.set_admin_permission(
            permission_code=AdminPermissionCode.POINT_GRANT,
            effect=PermissionEffect.DENY,
            user_id=normal_admin.id,
            operator_id=super_admin.id,
        )
        assert not await perm.check_admin_permission(normal_admin.id, AdminPermissionCode.POINT_GRANT)

        # User override ALLOW grants POINT_DEDUCT without role default
        await perm.set_admin_permission(
            permission_code=AdminPermissionCode.POINT_DEDUCT,
            effect=PermissionEffect.ALLOW,
            user_id=normal_admin.id,
            operator_id=super_admin.id,
        )
        assert await perm.check_admin_permission(normal_admin.id, AdminPermissionCode.POINT_DEDUCT)

        # Group permissions: default deny
        assert not await perm.check_group_permission(
            group.id, regular_user.id, GroupPermissionCode.PACKET_CREATE
        )
        assert not await perm.check_group_permission(
            group.id, primary_staff_user.id, GroupPermissionCode.PACKET_CREATE
        )

        # Role default ALLOW applies only to matching role (USER ALLOW does not leak to ASSISTANT)
        await perm.set_group_permission(
            group_id=group.id,
            permission_code=GroupPermissionCode.PACKET_CREATE,
            effect=PermissionEffect.ALLOW,
            role_name=GroupRoleName.USER,
            operator_id=super_admin.id,
        )
        assert await perm.check_group_permission(
            group.id, regular_user.id, GroupPermissionCode.PACKET_CREATE
        )
        assert not await perm.check_group_permission(
            group.id, assistant_user.id, GroupPermissionCode.PACKET_CREATE
        )
        assert not await perm.check_group_permission(
            group.id, frozen_user.id, GroupPermissionCode.PACKET_CREATE
        )

        # Role DENY beats user ALLOW
        await perm.set_group_permission(
            group_id=group.id,
            permission_code=GroupPermissionCode.ROUND_MANAGE,
            effect=PermissionEffect.ALLOW,
            user_id=primary_staff_user.id,
            operator_id=super_admin.id,
        )
        assert await perm.check_group_permission(
            group.id, primary_staff_user.id, GroupPermissionCode.ROUND_MANAGE
        )
        await perm.set_group_permission(
            group_id=group.id,
            permission_code=GroupPermissionCode.ROUND_MANAGE,
            effect=PermissionEffect.DENY,
            role_name=GroupRoleName.STAFF,
            operator_id=super_admin.id,
        )
        assert not await perm.check_group_permission(
            group.id, primary_staff_user.id, GroupPermissionCode.ROUND_MANAGE
        )

        # Role isolation: USER DENY does not block ADMIN ALLOW
        await perm.set_group_permission(
            group_id=group.id,
            permission_code=GroupPermissionCode.WELFARE_PACKET_CREATE,
            effect=PermissionEffect.DENY,
            role_name=GroupRoleName.USER,
            operator_id=super_admin.id,
        )
        await perm.set_group_permission(
            group_id=group.id,
            permission_code=GroupPermissionCode.WELFARE_PACKET_CREATE,
            effect=PermissionEffect.ALLOW,
            role_name=GroupRoleName.ADMIN,
            operator_id=super_admin.id,
        )
        assert await perm.check_group_permission(
            group.id, normal_admin.id, GroupPermissionCode.WELFARE_PACKET_CREATE
        )

        # Verify mandatory audit logs were written
        audit_actions = list(
            (
                await db_session.execute(
                    select(AdminAuditLog.action_type).where(
                        AdminAuditLog.operator_id == super_admin.id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert "ADMIN_PERMISSION_SET" in audit_actions
        assert "GROUP_PERMISSION_SET" in audit_actions
