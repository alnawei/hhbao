"""Management Bot router handling admin-only platform management flows (BOT_FLOW.md §2)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from math import ceil
import secrets
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.types import User as TgUser
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bots.management.keyboards import (
    build_audit_back_keyboard,
    build_audit_list_keyboard,
    build_bot_management_menu,
    build_confirm_add_bot_keyboard,
    build_confirm_group_param_keyboard,
    build_confirm_operation_keyboard,
    build_confirm_scheduled_welfare_keyboard,
    build_confirm_staff_op_keyboard,
    build_confirm_welfare_keyboard,
    build_group_config_keyboard,
    build_group_detail_keyboard,
    build_group_list_keyboard,
    build_group_management_menu,
    build_group_permissions_keyboard,
    build_management_main_menu,
    build_packet_claims_pagination_keyboard,
    build_packet_detail_keyboard,
    build_packet_list_keyboard,
    build_packet_management_menu,
    build_round_detail_keyboard,
    build_round_list_keyboard,
    build_scheduled_welfare_group_select_keyboard,
    build_settings_menu_keyboard,
    build_staff_back_home_keyboard,
    build_staff_bot_select_keyboard,
    build_staff_detail_keyboard,
    build_staff_list_keyboard,
    build_staff_management_menu,
    build_staff_pick_for_bot_keyboard,
    build_staff_restricted_menu,
    build_stats_back_keyboard,
    build_stats_menu_keyboard,
    build_tasks_list_keyboard,
    build_user_detail_keyboard,
    build_user_list_keyboard,
    build_user_management_menu,
    build_user_records_pagination_keyboard,
    build_welfare_group_select_keyboard,
    build_welfare_menu_keyboard,
)
from app.core.exceptions import AppError
from app.models.enums import (
    AdminPermissionCode,
    AssignmentRole,
    BotType,
    GroupPermissionCode,
    GroupRoleName,
    PacketStatus,
    PacketType,
    PermissionEffect,
    RoundStatus,
    StaffStatus,
    UserStatus,
)
from app.models.staff import StaffMember
from app.repositories.staff_repository import MAX_ASSISTANTS_SETTING_KEY
from app.schemas.group import GroupConfigUpdateRequest
from app.schemas.user import UserDetailResponse
from app.services.alert_service import AlertService
from app.services.audit_service import AuditService
from app.services.bot_service import BotService
from app.services.claim_service import ClaimService
from app.services.group_service import GroupService
from app.services.invitation_service import InvitationService
from app.services.packet_service import PacketService
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.round_service import RoundService
from app.services.staff_fund_service import StaffFundService
from app.services.staff_service import StaffService
from app.services.statistics_service import StatisticsService
from app.services.task_recovery_service import TaskRecoveryService
from app.services.user_service import UserService
from app.utils.decimal_utils import TWO_PLACES, format_points, parse_decimal_amount

PAGE_SIZE = 5


class AddInteractionBotStates(StatesGroup):
    waiting_token = State()
    confirming = State()


class UserSearchStates(StatesGroup):
    waiting_query = State()


class PointGrantStates(StatesGroup):
    waiting_amount = State()
    waiting_reason = State()
    confirming = State()


class PointDeductStates(StatesGroup):
    waiting_amount = State()
    waiting_reason = State()
    confirming = State()


class UserFreezeStates(StatesGroup):
    waiting_reason = State()
    confirming = State()


class UserUnfreezeStates(StatesGroup):
    confirming = State()


class WelfarePacketStates(StatesGroup):
    waiting_amount = State()
    waiting_count = State()
    confirming = State()


class AddStaffStates(StatesGroup):
    waiting_telegram_id = State()


class StaffFundOpStates(StatesGroup):
    waiting_amount = State()
    waiting_reason = State()
    confirming = State()


class SystemSettingStates(StatesGroup):
    waiting_max_assistants = State()


class GroupParamEditStates(StatesGroup):
    waiting_value = State()
    confirming = State()


class ScheduledWelfareStates(StatesGroup):
    waiting_amount = State()
    waiting_count = State()
    waiting_delay_minutes = State()
    confirming = State()


def _format_user_detail(detail: UserDetailResponse) -> str:
    username_text = f"@{detail.username}" if detail.username else "未设置"
    freeze_line = f"\n冻结原因：{detail.frozen_reason}" if detail.frozen_reason else ""
    return (
        "👤 用户资料\n\n"
        f"内部 ID：{detail.id}\n"
        f"Telegram ID：{detail.telegram_user_id}\n"
        f"Username：{username_text}\n"
        f"姓名：{detail.first_name or '未设置'}\n"
        f"注册时间：{detail.created_at.strftime('%Y-%m-%d %H:%M UTC')}\n"
        f"账户状态：{detail.status.value}{freeze_line}\n\n"
        f"可用积分：{format_points(detail.points.available_balance)}\n"
        f"冻结积分：{format_points(detail.points.frozen_balance)}\n"
        f"累计收入：{format_points(detail.points.total_earned)}\n"
        f"累计支出：{format_points(detail.points.total_spent)}"
    )


def create_management_router() -> Router:
    """Create isolated router instance for the singleton Management Bot."""
    router = Router(name="management_bot")

    async def _require_admin_user_id(
        tg_user: TgUser | int | None,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> int | None:
        if tg_user is None:
            return None
        telegram_user_id = tg_user if isinstance(tg_user, int) else tg_user.id
        async with session_factory() as session:
            bot_service = BotService(session)
            admin_user_id = await bot_service.resolve_active_admin_user_id(telegram_user_id)
            if admin_user_id is None:
                return None
            if not isinstance(tg_user, int):
                await UserService(session).identify_or_create_user(
                    telegram_user_id=tg_user.id,
                    username=tg_user.username,
                    first_name=tg_user.first_name,
                    last_name=tg_user.last_name,
                )
            return admin_user_id

    async def _require_active_staff(
        tg_user: TgUser | int | None,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> StaffMember | None:
        if tg_user is None:
            return None
        telegram_user_id = tg_user if isinstance(tg_user, int) else tg_user.id
        async with session_factory() as session:
            staff = await StaffService(session).resolve_active_staff_by_telegram_id(
                telegram_user_id
            )
            if staff is not None and not isinstance(tg_user, int):
                await UserService(session).identify_or_create_user(
                    telegram_user_id=tg_user.id,
                    username=tg_user.username,
                    first_name=tg_user.first_name,
                    last_name=tg_user.last_name,
                )
            return staff

    @router.message(Command("start", "menu"))
    async def cmd_start(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        admin_user_id = await _require_admin_user_id(message.from_user, session_factory)
        if admin_user_id is not None:
            await state.clear()
            await message.answer("🏠 管理后台", reply_markup=build_management_main_menu())
            return
        staff = await _require_active_staff(message.from_user, session_factory)
        if staff is not None:
            await state.clear()
            await message.answer(
                "👨‍💼 工作人员工作台（受限菜单）\n仅可访问您已授权群组的数据、专属邀请链接与个人礼包资金账户。",
                reply_markup=build_staff_restricted_menu(),
            )
            return
        await message.answer("无权限访问管理后台。")

    @router.callback_query(F.data == "mgmt:home")
    async def cb_home(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        if callback.message is not None:
            await callback.message.answer("🏠 管理后台", reply_markup=build_management_main_menu())
        await callback.answer()

    # ------------------------------------------------------------------ #
    # Bot Management (Phase 2)
    # ------------------------------------------------------------------ #
    @router.callback_query(F.data == "mgmt:bots")
    async def cb_bots_menu(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        if callback.message is not None:
            await callback.message.answer("🤖 Bot 管理", reply_markup=build_bot_management_menu())
        await callback.answer()

    @router.callback_query(
        F.data.in_({"mgmt:bots:list", "mgmt:bots:user_service", "mgmt:bots:interaction"})
    )
    async def cb_bots_list(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_manager: Any = None,
        token_cipher: Any = None,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        bot_type_filter: BotType | None = None
        if callback.data == "mgmt:bots:user_service":
            bot_type_filter = BotType.USER_SERVICE
        elif callback.data == "mgmt:bots:interaction":
            bot_type_filter = BotType.GROUP_INTERACTION

        async with session_factory() as session:
            service = BotService(
                session,
                token_cipher=token_cipher,
                bot_manager=bot_manager,
            )
            bots = await service.list_bots(bot_type=bot_type_filter)

        if not bots:
            text = "暂无符合条件的 Bot 记录。"
        else:
            lines = ["📋 Bot 列表"]
            for b in bots:
                bound = f" | 绑定群：{b.bound_group_name}" if b.bound_group_name else ""
                lines.append(
                    f"#{b.id} [{b.bot_type.value}] @{b.bot_username} "
                    f"状态：{b.status.value}/{b.runtime_status.value}{bound}"
                )
            text = "\n".join(lines)
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_bot_management_menu())
        await callback.answer()

    @router.callback_query(F.data == "mgmt:bots:runtime")
    async def cb_bots_runtime(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_manager: Any = None,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        async with session_factory() as session:
            service = BotService(session, bot_manager=bot_manager)
            bots = await service.list_bots()
        lines = ["🔍 Bot 运行状态"]
        for b in bots:
            lines.append(
                f"#{b.id} @{b.bot_username} [{b.bot_type.value}] → {b.runtime_status.value}"
            )
        if len(lines) == 1:
            lines.append("暂无已注册 Bot。")
        if callback.message is not None:
            await callback.message.answer("\n".join(lines), reply_markup=build_bot_management_menu())
        await callback.answer()

    @router.callback_query(F.data == "mgmt:bots:add")
    async def cb_bots_add_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.set_state(AddInteractionBotStates.waiting_token)
        if callback.message is not None:
            await callback.message.answer("请发送待注册的群互动 Bot Token（验证后将加密保存）：")
        await callback.answer()

    @router.message(AddInteractionBotStates.waiting_token)
    async def msg_bots_add_token(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        token_verifier: Any = None,
    ) -> None:
        if message.chat.type != "private":
            return
        if await _require_admin_user_id(message.from_user, session_factory) is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return

        raw_token = (message.text or "").strip()
        async with session_factory() as session:
            service = BotService(session, token_verifier=token_verifier)
            try:
                identity = await service.verify_token(raw_token)
            except AppError as exc:
                await message.answer(f"Token 验证失败：{exc.message}")
                return

        await state.update_data(
            pending_token=raw_token,
            bot_name=identity.bot_name,
            bot_username=identity.bot_username,
            telegram_bot_id=identity.telegram_bot_id,
        )
        await state.set_state(AddInteractionBotStates.confirming)
        await message.answer(
            "已验证群互动 Bot：\n"
            f"名称：{identity.bot_name}\n"
            f"用户名：@{identity.bot_username}\n"
            f"Bot ID：{identity.telegram_bot_id}\n\n"
            "请确认是否加密保存并上线？",
            reply_markup=build_confirm_add_bot_keyboard(),
        )

    @router.callback_query(F.data == "mgmt:bots:add_confirm")
    async def cb_bots_add_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_manager: Any = None,
        token_cipher: Any = None,
        token_verifier: Any = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return

        data = await state.get_data()
        raw_token = data.get("pending_token")
        if not raw_token:
            await callback.answer("没有待确认的 Bot Token。", show_alert=True)
            return

        async with session_factory() as session:
            service = BotService(
                session,
                token_cipher=token_cipher,
                token_verifier=token_verifier,
                bot_manager=bot_manager,
            )
            try:
                created = await service.register_bot(
                    bot_type=BotType.GROUP_INTERACTION,
                    raw_token=raw_token,
                    operator_id=admin_user_id,
                    auto_start=True,
                )
            except AppError as exc:
                await state.clear()
                if callback.message is not None:
                    await callback.message.answer(f"添加失败：{exc.message}")
                await callback.answer()
                return

        await state.clear()
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 群互动 Bot 添加成功\n#{created.id} @{created.bot_username}\n"
                "请前往「群组管理」完成 1:1 群组绑定。",
                reply_markup=build_bot_management_menu(),
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:bots:add_cancel")
    async def cb_bots_add_cancel(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        if callback.message is not None:
            await callback.message.answer(
                "已取消添加 Bot。", reply_markup=build_bot_management_menu()
            )
        await callback.answer()

    # ------------------------------------------------------------------ #
    # Group Management (Phase 2)
    # ------------------------------------------------------------------ #
    @router.callback_query(F.data == "mgmt:groups")
    async def cb_groups_menu(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        if callback.message is not None:
            await callback.message.answer("🏘 群组管理", reply_markup=build_group_management_menu())
        await callback.answer()

    @router.callback_query(F.data == "mgmt:groups:list")
    async def cb_groups_list(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        async with session_factory() as session:
            service = GroupService(session)
            groups = await service.list_groups()
        if not groups:
            text = "暂无群组记录。"
            markup = build_group_management_menu()
        else:
            lines = ["📋 群组列表（点击查看详情、参数开关与权限）"]
            for g in groups:
                bot_label = (
                    f"@{g.interaction_bot_username}" if g.interaction_bot_username else "未绑定"
                )
                lines.append(
                    f"#{g.id} {g.group_name} ({g.telegram_chat_id}) | Bot：{bot_label} | {g.status.value}"
                )
            text = "\n".join(lines)
            markup = build_group_list_keyboard(groups)
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=markup)
        await callback.answer()

    @router.callback_query(F.data == "mgmt:groups:bind_help")
    async def cb_groups_bind_help(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        if callback.message is not None:
            await callback.message.answer(
                "群组与群互动 Bot 严格遵循 1:1 有效绑定。可通过管理接口 POST /api/v1/groups/{group_id}/bind-bot 完成绑定。",
                reply_markup=build_group_management_menu(),
            )
        await callback.answer()

    # ------------------------------------------------------------------ #
    # User & Point Management (Phase 3 - BOT_FLOW.md §2.2)
    # ------------------------------------------------------------------ #
    @router.callback_query(F.data == "mgmt:users")
    async def cb_users_menu(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        if callback.message is not None:
            await callback.message.answer("👥 用户管理", reply_markup=build_user_management_menu())
        await callback.answer()

    @router.callback_query(F.data == "mgmt:users:points_help")
    async def cb_users_points_help(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        if callback.message is not None:
            await callback.message.answer(
                "💰 积分管理说明：\n"
                "请先通过「搜索用户」或「用户列表」打开用户详情，再执行 [发放积分]（需 POINT_GRANT 权限）或 [扣除积分]（需 POINT_DEDUCT 权限）。\n"
                "扣除积分仅限可用积分，严禁扣除冻结积分，原因必填且需二次确认。",
                reply_markup=build_user_management_menu(),
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:users:search")
    async def cb_users_search_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.set_state(UserSearchStates.waiting_query)
        if callback.message is not None:
            await callback.message.answer("请输入要搜索的 Telegram ID、内部 ID、用户名或姓名：")
        await callback.answer()

    @router.message(UserSearchStates.waiting_query)
    async def msg_users_search_query(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        if await _require_admin_user_id(message.from_user, session_factory) is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        query = (message.text or "").strip()
        if not query:
            await message.answer("搜索关键字不能为空，请重新输入：")
            return
        await state.clear()
        async with session_factory() as session:
            result = await UserService(session).search_users(
                query=query,
                page=1,
                page_size=PAGE_SIZE,
            )
        if not result.items:
            await message.answer("未找到匹配的用户。", reply_markup=build_user_management_menu())
            return
        await message.answer(
            f"🔍 搜索结果（共 {result.total} 位）：",
            reply_markup=build_user_list_keyboard(
                users=result.items,
                callback_prefix="mgmt:users:list",
                page=1,
                total_pages=1,
            ),
        )

    @router.callback_query(F.data.startswith("mgmt:users:list:"))
    async def cb_users_list(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            page = max(int((callback.data or "").split(":")[3]), 1)
        except (IndexError, ValueError):
            await callback.answer("无效的页码。", show_alert=True)
            return
        async with session_factory() as session:
            result = await UserService(session).list_users(page=page, page_size=PAGE_SIZE)
        total_pages = max(ceil(result.total / PAGE_SIZE), 1)
        if callback.message is not None:
            await callback.message.answer(
                f"📋 用户列表（第 {page}/{total_pages} 页，共 {result.total} 位）",
                reply_markup=build_user_list_keyboard(
                    users=result.items,
                    callback_prefix="mgmt:users:list",
                    page=page,
                    total_pages=total_pages,
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:users:frozen:"))
    async def cb_users_frozen_list(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            page = max(int((callback.data or "").split(":")[3]), 1)
        except (IndexError, ValueError):
            await callback.answer("无效的页码。", show_alert=True)
            return
        async with session_factory() as session:
            result = await UserService(session).list_users(
                status=UserStatus.FROZEN,
                page=page,
                page_size=PAGE_SIZE,
            )
        total_pages = max(ceil(result.total / PAGE_SIZE), 1)
        title = f"🔒 冻结用户列表（第 {page}/{total_pages} 页，共 {result.total} 位）"
        if not result.items:
            title += "\n当前无冻结用户。"
        if callback.message is not None:
            await callback.message.answer(
                title,
                reply_markup=build_user_list_keyboard(
                    users=result.items,
                    callback_prefix="mgmt:users:frozen",
                    page=page,
                    total_pages=total_pages,
                ),
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:users:stats")
    async def cb_users_stats(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        async with session_factory() as session:
            stats = await UserService(session).get_user_statistics()
        text = (
            "📊 用户统计\n\n"
            f"用户总数：{stats.total_users}\n"
            f"正常用户：{stats.active_users}\n"
            f"冻结用户：{stats.frozen_users}\n"
            f"禁用用户：{stats.disabled_users}\n"
            f"可用积分总量：{format_points(stats.total_available_points)}\n"
            f"冻结积分总量：{format_points(stats.total_frozen_points)}"
        )
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_user_management_menu())
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:user:detail:"))
    async def cb_user_detail(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            target_user_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的用户 ID。", show_alert=True)
            return
        await state.clear()
        async with session_factory() as session:
            try:
                detail = await UserService(session).get_user_detail(target_user_id)
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        if callback.message is not None:
            await callback.message.answer(
                _format_user_detail(detail),
                reply_markup=build_user_detail_keyboard(target_user_id),
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:user:op_cancel")
    async def cb_user_op_cancel(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        data = await state.get_data()
        target_user_id = data.get("target_user_id")
        await state.clear()
        markup = (
            build_user_detail_keyboard(int(target_user_id))
            if target_user_id
            else build_user_management_menu()
        )
        if callback.message is not None:
            await callback.message.answer("已取消本次操作。", reply_markup=markup)
        await callback.answer()

    # ---------------------- Grant Flow (POINT_GRANT) ---------------------- #
    @router.callback_query(F.data.startswith("mgmt:user:grant:"))
    async def cb_user_grant_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            target_user_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的用户 ID。", show_alert=True)
            return
        async with session_factory() as session:
            allowed = await PermissionService(session).check_admin_permission(
                admin_user_id,
                AdminPermissionCode.POINT_GRANT,
            )
            if not allowed:
                await callback.answer("无 POINT_GRANT 权限，操作已拒绝。", show_alert=True)
                return
            try:
                detail = await UserService(session).get_user_detail(target_user_id)
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        await state.clear()
        await state.update_data(target_user_id=target_user_id)
        await state.set_state(PointGrantStates.waiting_amount)
        if callback.message is not None:
            await callback.message.answer(
                f"{_format_user_detail(detail)}\n\n请输入发放积分金额（大于 0，最多两位小数）："
            )
        await callback.answer()

    @router.message(PointGrantStates.waiting_amount)
    async def msg_user_grant_amount(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        if await _require_admin_user_id(message.from_user, session_factory) is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        try:
            parsed = parse_decimal_amount(message.text or "", field_name="发放金额")
        except AppError as exc:
            await message.answer(f"金额无效：{exc.message}，请重新输入：")
            return
        await state.update_data(amount=format_points(parsed))
        await state.set_state(PointGrantStates.waiting_reason)
        await message.answer("请输入发放原因：")

    @router.message(PointGrantStates.waiting_reason)
    async def msg_user_grant_reason(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        admin_user_id = await _require_admin_user_id(message.from_user, session_factory)
        if admin_user_id is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        reason = (message.text or "").strip() or "管理员发放积分"
        data = await state.get_data()
        target_user_id = int(data["target_user_id"])
        amount = Decimal(str(data["amount"])).quantize(TWO_PLACES)
        async with session_factory() as session:
            detail = await UserService(session).get_user_detail(target_user_id)
        avail_after = (detail.points.available_balance + amount).quantize(TWO_PLACES)
        token = secrets.token_hex(8)
        await state.update_data(reason=reason, confirm_token=token)
        await state.set_state(PointGrantStates.confirming)
        preview = (
            "💰 发放积分预览（请二次确认）\n\n"
            f"操作人内部 ID：{admin_user_id}\n"
            f"目标用户：#{detail.id} ({detail.telegram_user_id})\n"
            f"当前可用积分：{format_points(detail.points.available_balance)}\n"
            f"发放金额：+{format_points(amount)}\n"
            f"变动后可用积分：{format_points(avail_after)}\n"
            f"原因：{reason}"
        )
        await message.answer(
            preview,
            reply_markup=build_confirm_operation_keyboard(f"mgmt:user:grant_confirm:{token}"),
        )

    @router.callback_query(F.data.startswith("mgmt:user:grant_confirm:"))
    async def cb_user_grant_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
        bot_manager: Any = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        token = (callback.data or "").split(":")[3]
        data = await state.get_data()
        if data.get("confirm_token") != token:
            await callback.answer("该操作已处理或已取消，请勿重复确认。", show_alert=True)
            return
        target_user_id = int(data["target_user_id"])
        amount = Decimal(str(data["amount"])).quantize(TWO_PLACES)
        reason = str(data["reason"])
        async with session_factory() as session:
            try:
                res = await PointService(session, notifier=bot_manager).admin_grant_points(
                    operator_id=admin_user_id,
                    user_id=target_user_id,
                    amount=amount,
                    reason=reason,
                    idempotency_key=f"bot_grant:{token}",
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                await state.clear()
                if callback.message is not None:
                    await callback.message.answer(
                        f"❌ 发放失败：{exc.message}",
                        reply_markup=build_user_detail_keyboard(target_user_id),
                    )
                await callback.answer()
                return
        await state.clear()
        notify_text = "已通知用户" if res.user_notified else "未发送私聊通知（无在线通知 Bot 或发送失败）"
        if callback.message is not None:
            await callback.message.answer(
                "✅ 发放积分成功\n"
                f"流水号：{res.transaction.transaction_no}\n"
                f"变动积分：+{format_points(res.transaction.amount)}\n"
                f"当前可用积分：{format_points(res.account.available_balance)}\n"
                f"冻结积分：{format_points(res.account.frozen_balance)}\n"
                f"用户通知：{notify_text}",
                reply_markup=build_user_detail_keyboard(target_user_id),
            )
        await callback.answer()

    # ---------------------- Deduct Flow (POINT_DEDUCT, 8 Steps) ---------------------- #
    @router.callback_query(F.data.startswith("mgmt:user:deduct:"))
    async def cb_user_deduct_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        # Step 1: Verify POINT_DEDUCT permission (default deny)
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            target_user_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的用户 ID。", show_alert=True)
            return
        async with session_factory() as session:
            allowed = await PermissionService(session).check_admin_permission(
                admin_user_id,
                AdminPermissionCode.POINT_DEDUCT,
            )
            if not allowed:
                await callback.answer("无 POINT_DEDUCT 权限，操作已拒绝。", show_alert=True)
                return
            try:
                detail = await UserService(session).get_user_detail(target_user_id)
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        # Step 2: Display user profile + available balance (explicitly excluding frozen)
        await state.clear()
        await state.update_data(target_user_id=target_user_id)
        await state.set_state(PointDeductStates.waiting_amount)
        if callback.message is not None:
            await callback.message.answer(
                f"{_format_user_detail(detail)}\n\n"
                f"⚠️ 只能扣除可用积分，严禁扣除冻结积分（当前可用积分：{format_points(detail.points.available_balance)}，"
                f"冻结积分：{format_points(detail.points.frozen_balance)}）。\n"
                "请输入扣除金额（大于 0，最多两位小数，不超过可用积分）："
            )
        await callback.answer()

    @router.message(PointDeductStates.waiting_amount)
    async def msg_user_deduct_amount(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        if await _require_admin_user_id(message.from_user, session_factory) is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        # Step 3: Validate amount > 0, <= 2 decimals, <= available_balance
        try:
            parsed = parse_decimal_amount(message.text or "", field_name="扣除金额")
        except AppError as exc:
            await message.answer(f"金额无效：{exc.message}，请重新输入：")
            return
        data = await state.get_data()
        target_user_id = int(data["target_user_id"])
        async with session_factory() as session:
            detail = await UserService(session).get_user_detail(target_user_id)
        if detail.points.available_balance < parsed:
            if detail.points.available_balance + detail.points.frozen_balance >= parsed:
                await message.answer(
                    f"可用积分不足（当前可用 {format_points(detail.points.available_balance)}，"
                    f"冻结积分 {format_points(detail.points.frozen_balance)} 不可扣除），请重新输入："
                )
            else:
                await message.answer(
                    f"可用积分不足（当前可用 {format_points(detail.points.available_balance)}），请重新输入："
                )
            return
        await state.update_data(amount=format_points(parsed))
        await state.set_state(PointDeductStates.waiting_reason)
        # Step 4: Mandatory reason input
        await message.answer("请输入扣除原因（必填）：")

    @router.message(PointDeductStates.waiting_reason)
    async def msg_user_deduct_reason(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        admin_user_id = await _require_admin_user_id(message.from_user, session_factory)
        if admin_user_id is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        reason = (message.text or "").strip()
        if not reason:
            await message.answer("扣除原因不能为空，请重新输入：")
            return
        data = await state.get_data()
        target_user_id = int(data["target_user_id"])
        amount = Decimal(str(data["amount"])).quantize(TWO_PLACES)
        async with session_factory() as session:
            detail = await UserService(session).get_user_detail(target_user_id)
        avail_after = (detail.points.available_balance - amount).quantize(TWO_PLACES)
        token = secrets.token_hex(8)
        await state.update_data(reason=reason, confirm_token=token)
        await state.set_state(PointDeductStates.confirming)
        # Step 5 & 6: Preview + double confirmation with anti-replay token
        preview = (
            "📤 扣除积分预览（请二次确认）\n\n"
            f"操作人内部 ID：{admin_user_id}\n"
            f"目标用户：#{detail.id} ({detail.telegram_user_id})\n"
            f"变动前可用积分：{format_points(detail.points.available_balance)}\n"
            f"扣除金额：-{format_points(amount)}\n"
            f"变动后可用积分：{format_points(avail_after)}\n"
            f"冻结积分：{format_points(detail.points.frozen_balance)}（不受影响）\n"
            f"扣除原因：{reason}"
        )
        await message.answer(
            preview,
            reply_markup=build_confirm_operation_keyboard(f"mgmt:user:deduct_confirm:{token}"),
        )

    @router.callback_query(F.data.startswith("mgmt:user:deduct_confirm:"))
    async def cb_user_deduct_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
        bot_manager: Any = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        token = (callback.data or "").split(":")[3]
        data = await state.get_data()
        if data.get("confirm_token") != token:
            await callback.answer("该操作已处理或已取消，请勿重复确认。", show_alert=True)
            return
        target_user_id = int(data["target_user_id"])
        amount = Decimal(str(data["amount"])).quantize(TWO_PLACES)
        reason = str(data["reason"])
        # Step 7: Execute atomic negative ADMIN_DEDUCT with audit & notification
        async with session_factory() as session:
            try:
                res = await PointService(session, notifier=bot_manager).admin_deduct_points(
                    operator_id=admin_user_id,
                    user_id=target_user_id,
                    amount=amount,
                    reason=reason,
                    idempotency_key=f"bot_deduct:{token}",
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                await state.clear()
                if callback.message is not None:
                    await callback.message.answer(
                        f"❌ 扣除失败（未产生任何成功流水）：{exc.message}",
                        reply_markup=build_user_detail_keyboard(target_user_id),
                    )
                await callback.answer()
                return
        await state.clear()
        # Step 8: Show result & user notification status
        notify_text = "已通知用户" if res.user_notified else "未发送私聊通知（无在线通知 Bot 或发送失败）"
        if callback.message is not None:
            await callback.message.answer(
                "✅ 扣除积分成功\n"
                f"流水号：{res.transaction.transaction_no}\n"
                f"变动积分：{format_points(res.transaction.amount)}\n"
                f"变动前可用积分：{format_points(res.transaction.available_before)}\n"
                f"变动后可用积分：{format_points(res.account.available_balance)}\n"
                f"冻结积分：{format_points(res.account.frozen_balance)}（未受影响）\n"
                f"原因：{reason}\n"
                f"用户通知：{notify_text}",
                reply_markup=build_user_detail_keyboard(target_user_id),
            )
        await callback.answer()

    # ---------------------- Freeze / Unfreeze Flows ---------------------- #
    @router.callback_query(F.data.startswith("mgmt:user:freeze:"))
    async def cb_user_freeze_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            target_user_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的用户 ID。", show_alert=True)
            return
        await state.clear()
        await state.update_data(target_user_id=target_user_id)
        await state.set_state(UserFreezeStates.waiting_reason)
        if callback.message is not None:
            await callback.message.answer("请输入冻结原因（必填）：")
        await callback.answer()

    @router.message(UserFreezeStates.waiting_reason)
    async def msg_user_freeze_reason(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        if await _require_admin_user_id(message.from_user, session_factory) is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        reason = (message.text or "").strip()
        if not reason:
            await message.answer("冻结原因不能为空，请重新输入：")
            return
        data = await state.get_data()
        target_user_id = int(data["target_user_id"])
        token = secrets.token_hex(8)
        await state.update_data(reason=reason, confirm_token=token)
        await state.set_state(UserFreezeStates.confirming)
        await message.answer(
            f"🔒 确认冻结用户 #{target_user_id}？\n原因：{reason}\n"
            "冻结后用户仍可查询个人信息，但禁止使用积分与参与活动。",
            reply_markup=build_confirm_operation_keyboard(f"mgmt:user:freeze_confirm:{token}"),
        )

    @router.callback_query(F.data.startswith("mgmt:user:freeze_confirm:"))
    async def cb_user_freeze_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        token = (callback.data or "").split(":")[3]
        data = await state.get_data()
        if data.get("confirm_token") != token:
            await callback.answer("该操作已处理或已取消。", show_alert=True)
            return
        target_user_id = int(data["target_user_id"])
        reason = str(data["reason"])
        await state.clear()
        async with session_factory() as session:
            try:
                detail = await UserService(session).freeze_user(
                    user_id=target_user_id,
                    operator_id=admin_user_id,
                    reason=reason,
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                if callback.message is not None:
                    await callback.message.answer(
                        f"冻结失败：{exc.message}",
                        reply_markup=build_user_detail_keyboard(target_user_id),
                    )
                await callback.answer()
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 用户 #{detail.id} 已冻结。\n{_format_user_detail(detail)}",
                reply_markup=build_user_detail_keyboard(target_user_id),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:user:unfreeze:"))
    async def cb_user_unfreeze_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            target_user_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的用户 ID。", show_alert=True)
            return
        token = secrets.token_hex(8)
        await state.clear()
        await state.update_data(target_user_id=target_user_id, confirm_token=token)
        await state.set_state(UserUnfreezeStates.confirming)
        if callback.message is not None:
            await callback.message.answer(
                f"🔓 确认解除用户 #{target_user_id} 的冻结状态？",
                reply_markup=build_confirm_operation_keyboard(f"mgmt:user:unfreeze_confirm:{token}"),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:user:unfreeze_confirm:"))
    async def cb_user_unfreeze_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        token = (callback.data or "").split(":")[3]
        data = await state.get_data()
        if data.get("confirm_token") != token:
            await callback.answer("该操作已处理或已取消。", show_alert=True)
            return
        target_user_id = int(data["target_user_id"])
        await state.clear()
        async with session_factory() as session:
            try:
                detail = await UserService(session).unfreeze_user(
                    user_id=target_user_id,
                    operator_id=admin_user_id,
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                if callback.message is not None:
                    await callback.message.answer(
                        f"解冻失败：{exc.message}",
                        reply_markup=build_user_detail_keyboard(target_user_id),
                    )
                await callback.answer()
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 用户 #{detail.id} 已解除冻结。\n{_format_user_detail(detail)}",
                reply_markup=build_user_detail_keyboard(target_user_id),
            )
        await callback.answer()

    # ---------------------- Admin View User Records ---------------------- #
    @router.callback_query(F.data.startswith("mgmt:user:tx:"))
    async def cb_admin_user_tx(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        try:
            target_user_id = int(parts[3])
            page = max(int(parts[4]), 1)
        except (IndexError, ValueError):
            await callback.answer("无效的参数。", show_alert=True)
            return
        async with session_factory() as session:
            result = await PointService(session).list_transactions(
                target_user_id,
                page=page,
                page_size=PAGE_SIZE,
            )
        total_pages = max(ceil(result.total / PAGE_SIZE), 1)
        lines = [
            f"📒 用户 #{target_user_id} 积分流水（第 {page}/{total_pages} 页，共 {result.total} 条）"
        ]
        if not result.items:
            lines.append("暂无记录。")
        else:
            for item in result.items:
                sign = "+" if item.amount > 0 else ""
                lines.append(
                    f"• [{item.transaction_type.value}] {sign}{format_points(item.amount)} "
                    f"可用：{format_points(item.available_after)} "
                    f"冻结：{format_points(item.frozen_after)} "
                    f"| 操作人：{item.operator_id or '-'} | {item.reason or '-'}"
                )
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_user_records_pagination_keyboard(
                    callback_prefix="mgmt:user:tx",
                    user_id=target_user_id,
                    page=page,
                    total_pages=total_pages,
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:user:packets:"))
    async def cb_admin_user_packets(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        try:
            target_user_id = int(parts[3])
            page = max(int(parts[4]), 1)
        except (IndexError, ValueError):
            await callback.answer("无效的参数。", show_alert=True)
            return
        async with session_factory() as session:
            result = await UserService(session).list_user_packets(
                target_user_id,
                direction="ALL",
                page=page,
                page_size=PAGE_SIZE,
            )
        total_pages = max(ceil(max(result.sent_total, result.claimed_total) / PAGE_SIZE), 1)
        lines = [
            f"🧧 用户 #{target_user_id} 红包记录（发出 {result.sent_total} / 领取 {result.claimed_total}）"
        ]
        if result.sent_items:
            lines.append("发出：")
            for p in result.sent_items:
                lines.append(
                    f"• {p.packet_no} | {p.group_name} | 总 {format_points(p.total_points)} | {p.status.value}"
                )
        if result.claimed_items:
            lines.append("领取：")
            for c in result.claimed_items:
                lines.append(
                    f"• {c.packet_no} | {c.group_name} | 领 {format_points(c.claim_points)} | {c.claim_status.value}"
                )
        if not result.sent_items and not result.claimed_items:
            lines.append("暂无记录。")
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_user_records_pagination_keyboard(
                    callback_prefix="mgmt:user:packets",
                    user_id=target_user_id,
                    page=page,
                    total_pages=total_pages,
                ),
            )
        await callback.answer()

    # ------------------------------------------------------------------ #
    # Group Detail, Config Toggles & Single-Source Permissions (Phase 4)
    # ------------------------------------------------------------------ #
    @router.callback_query(F.data.startswith("mgmt:group:detail:"))
    async def cb_group_detail(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            group_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的群组 ID。", show_alert=True)
            return
        async with session_factory() as session:
            try:
                g = await GroupService(session).get_group(group_id)
                overview = (
                    await StaffService(session).get_bot_staff_overview(g.interaction_bot_id)
                    if g.interaction_bot_id is not None
                    else None
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        bot_label = f"@{g.interaction_bot_username}" if g.interaction_bot_username else "未绑定"
        primary_label = (
            overview.primary_staff.staff_display_name
            if overview is not None and overview.primary_staff is not None
            else "未分配"
        )
        assistants_label = (
            f"{len(overview.assistants)}/{overview.max_assistants_per_bot}"
            if overview is not None
            else "0/5"
        )
        text = (
            "🏘 群组信息\n\n"
            f"群组名称：{g.group_name}\n"
            f"Chat ID：{g.telegram_chat_id}\n"
            f"互动 Bot：{bot_label}\n"
            f"主要负责人：{primary_label}\n"
            f"协助人员：{assistants_label}\n"
            f"配置版本：v{g.config_version}\n"
            f"当前状态：{g.status.value}"
        )
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_group_detail_keyboard(group_id))
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:group:cfg:"))
    async def cb_group_cfg(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            group_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的群组 ID。", show_alert=True)
            return
        async with session_factory() as session:
            cfg = await GroupService(session).get_group_config(group_id)
        threshold_text = (
            "0（豁免）"
            if cfg.participation_balance_threshold == 0
            else f"严格大于 {format_points(cfg.participation_balance_threshold)}"
        )
        text = (
            f"⚙️ 群组参数与开关（v{cfg.config_version}）\n"
            "注：本表仅管理业务参数与开关，发包权限统一在「群组权限」中配置。\n\n"
            f"最低/最高红包积分：{format_points(cfg.min_packet_amount)} ~ {format_points(cfg.max_packet_amount)}\n"
            f"默认/最小/最大份数：{cfg.default_packet_count} / {cfg.min_packet_count} / {cfg.max_packet_count}\n"
            f"默认有效期：{cfg.default_expire_minutes} 分钟（允许 {cfg.min_expire_minutes}~{cfg.max_expire_minutes} 分钟）\n"
            f"参与门槛：{threshold_text}\n"
            f"普通红包开关：{'开启' if cfg.enable_normal_packet else '关闭'}\n"
            f"福利红包开关：{'开启' if cfg.enable_welfare_packet else '关闭'}\n"
            f"礼包接龙开关：{'开启' if cfg.enable_gift_round else '关闭'}"
        )
        if callback.message is not None:
            await callback.message.answer(
                text,
                reply_markup=build_group_config_keyboard(
                    group_id=group_id,
                    enable_normal=cfg.enable_normal_packet,
                    enable_welfare=cfg.enable_welfare_packet,
                    enable_gift_round=cfg.enable_gift_round,
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:group:stats:"))
    async def cb_group_stats(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            group_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的群组 ID。", show_alert=True)
            return
        async with session_factory() as session:
            st = await StatisticsService(session).get_platform_statistics(
                operator_id=admin_user_id, group_id=group_id
            )
        lines = [f"📊 群组 #{group_id} 运营统计"]
        if st.group_breakdown:
            g = st.group_breakdown[0]
            lines.extend(
                [
                    f"群组名称：{g.group_name}",
                    f"红包总数：{g.packets_count}（福利 {g.welfare_packets_count}）",
                    f"总积分：{format_points(g.total_packet_points)} | 已领取：{format_points(g.total_claimed_points)}",
                    f"领取人次：{g.claims_count} | 参与人数：{g.packet_participants_count}",
                    f"互动活跃用户：{g.interaction_active_users}",
                    f"邀请访问：{st.staff.total_invite_visits} | 归属新用户：{st.staff.total_attributed_users}",
                ]
            )
        else:
            lines.append("暂无统计数据。")
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines), reply_markup=build_group_detail_keyboard(group_id)
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:group:toggle:"))
    async def cb_group_cfg_toggle(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        try:
            group_id = int(parts[3])
            target = parts[4]
        except (IndexError, ValueError):
            await callback.answer("无效的参数。", show_alert=True)
            return
        async with session_factory() as session:
            svc = GroupService(session)
            cfg = await svc.get_group_config(group_id)
            if target == "normal":
                updated = await svc.update_group_config(
                    group_id=group_id,
                    payload=GroupConfigUpdateRequest(
                        enable_normal_packet=not cfg.enable_normal_packet
                    ),
                    operator_id=admin_user_id,
                )
            elif target == "welfare":
                updated = await svc.update_group_config(
                    group_id=group_id,
                    payload=GroupConfigUpdateRequest(
                        enable_welfare_packet=not cfg.enable_welfare_packet
                    ),
                    operator_id=admin_user_id,
                )
            elif target == "gift_round":
                updated = await svc.update_group_config(
                    group_id=group_id,
                    payload=GroupConfigUpdateRequest(
                        enable_gift_round=not cfg.enable_gift_round
                    ),
                    operator_id=admin_user_id,
                )
            else:
                await callback.answer("未知开关。", show_alert=True)
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 已更新配置版本为 v{updated.config_version}\n"
                f"普通红包：{'开启' if updated.enable_normal_packet else '关闭'} | "
                f"福利红包：{'开启' if updated.enable_welfare_packet else '关闭'} | "
                f"礼包接龙：{'开启' if updated.enable_gift_round else '关闭'}",
                reply_markup=build_group_config_keyboard(
                    group_id=group_id,
                    enable_normal=updated.enable_normal_packet,
                    enable_welfare=updated.enable_welfare_packet,
                    enable_gift_round=updated.enable_gift_round,
                ),
            )
        await callback.answer()

    _GROUP_EDIT_LABELS = {
        "min_amount": "最低红包积分（> 0，最多两位小数）",
        "max_amount": "最高红包积分（> 0，最多两位小数）",
        "default_count": "默认红包份数（正整数）",
        "default_expire": "默认有效期（1~1440 分钟）",
        "threshold": "参与门槛（0 为豁免，> 0 严格大于）",
    }

    @router.callback_query(F.data.startswith("mgmt:group:edit:"))
    async def cb_group_edit_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        try:
            group_id = int(parts[3])
            field_key = parts[4]
        except (IndexError, ValueError):
            await callback.answer("无效的参数。", show_alert=True)
            return
        if field_key not in _GROUP_EDIT_LABELS:
            await callback.answer("不支持修改该参数。", show_alert=True)
            return
        await state.clear()
        await state.update_data(group_id=group_id, field_key=field_key)
        await state.set_state(GroupParamEditStates.waiting_value)
        if callback.message is not None:
            await callback.message.answer(
                f"请输入群组 #{group_id} 新的{_GROUP_EDIT_LABELS[field_key]}："
            )
        await callback.answer()

    @router.message(GroupParamEditStates.waiting_value)
    async def msg_group_edit_value(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        if await _require_admin_user_id(message.from_user, session_factory) is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        data = await state.get_data()
        group_id = int(data["group_id"])
        field_key = str(data["field_key"])
        raw = (message.text or "").strip()
        try:
            if field_key in {"min_amount", "max_amount"}:
                val_str = format_points(parse_decimal_amount(raw, field_name=field_key))
            elif field_key == "threshold":
                val_str = format_points(
                    parse_decimal_amount(raw, field_name="threshold", allow_zero=True)
                )
            elif field_key == "default_count":
                if not raw.isascii() or not raw.isdigit() or int(raw) < 1:
                    raise ValueError("份数必须为正整数")
                val_str = str(int(raw))
            elif field_key == "default_expire":
                if not raw.isascii() or not raw.isdigit() or not (1 <= int(raw) <= 1440):
                    raise ValueError("有效期必须在 1 到 1440 分钟之间")
                val_str = str(int(raw))
            else:
                raise ValueError("不支持的字段")
        except (AppError, ValueError) as exc:
            msg = exc.message if isinstance(exc, AppError) else str(exc)
            await message.answer(f"输入无效：{msg}，请重新输入：")
            return
        token = secrets.token_hex(8)
        await state.update_data(new_value=val_str, confirm_token=token)
        await state.set_state(GroupParamEditStates.confirming)
        await message.answer(
            f"⚙️ 群组 #{group_id} 参数修改预览（请确认）\n"
            f"参数：{_GROUP_EDIT_LABELS[field_key]}\n"
            f"新值：{val_str}",
            reply_markup=build_confirm_group_param_keyboard(token, group_id=group_id),
        )

    @router.callback_query(F.data.startswith("mgmt:group:edit_confirm:"))
    async def cb_group_edit_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        token = (callback.data or "").split(":")[3]
        data = await state.get_data()
        if data.get("confirm_token") != token:
            await callback.answer("该操作已处理或已取消。", show_alert=True)
            return
        group_id = int(data["group_id"])
        field_key = str(data["field_key"])
        new_value = str(data["new_value"])
        await state.clear()
        payload_kwargs: dict[str, Any] = {}
        if field_key == "min_amount":
            payload_kwargs["min_packet_amount"] = Decimal(new_value)
        elif field_key == "max_amount":
            payload_kwargs["max_packet_amount"] = Decimal(new_value)
        elif field_key == "threshold":
            payload_kwargs["participation_balance_threshold"] = Decimal(new_value)
        elif field_key == "default_count":
            payload_kwargs["default_packet_count"] = int(new_value)
        elif field_key == "default_expire":
            payload_kwargs["default_expire_minutes"] = int(new_value)
        async with session_factory() as session:
            try:
                updated = await GroupService(session).update_group_config(
                    group_id=group_id,
                    payload=GroupConfigUpdateRequest(**payload_kwargs),
                    operator_id=admin_user_id,
                )
            except AppError as exc:
                if callback.message is not None:
                    await callback.message.answer(
                        f"❌ 修改失败：{exc.message}",
                        reply_markup=build_group_detail_keyboard(group_id),
                    )
                await callback.answer()
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 已更新群组 #{group_id} 参数（配置版本 v{updated.config_version}）",
                reply_markup=build_group_config_keyboard(
                    group_id=group_id,
                    enable_normal=updated.enable_normal_packet,
                    enable_welfare=updated.enable_welfare_packet,
                    enable_gift_round=updated.enable_gift_round,
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:group:perms:"))
    async def cb_group_perms(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            group_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的群组 ID。", show_alert=True)
            return
        async with session_factory() as session:
            rows = await PermissionService(session).list_group_permissions(group_id)
        lines = [f"🔐 群组 #{group_id} 权限配置（唯一权限源 group_permissions，默认拒绝）"]
        if not rows:
            lines.append("当前无显式权限规则（全部默认拒绝）。")
        else:
            for r in rows:
                target = f"角色:{r.role_name}" if r.role_name else f"用户:{r.user_id}"
                lines.append(f"• {target} | {r.permission_code} → {r.effect}")
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_group_permissions_keyboard(group_id),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:group:perm:"))
    async def cb_group_perm_set(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        try:
            group_id = int(parts[3])
            role_name = GroupRoleName(parts[4])
            perm_code = GroupPermissionCode(parts[5])
            effect = PermissionEffect(parts[6])
        except (IndexError, ValueError):
            await callback.answer("无效的权限参数。", show_alert=True)
            return
        async with session_factory() as session:
            await PermissionService(session).set_group_permission(
                group_id=group_id,
                permission_code=perm_code,
                effect=effect,
                role_name=role_name,
                operator_id=admin_user_id,
                source_info={"channel": "management_bot", "bot_id": bot_id},
            )
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 已更新权限：{role_name.value} | {perm_code.value} → {effect.value}",
                reply_markup=build_group_permissions_keyboard(group_id),
            )
        await callback.answer()

    # ------------------------------------------------------------------ #
    # Red Packet Management (Phase 4 - BOT_FLOW.md §2.7)
    # ------------------------------------------------------------------ #
    @router.callback_query(F.data == "mgmt:packets")
    async def cb_packets_menu(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        if callback.message is not None:
            await callback.message.answer("🧧 红包管理", reply_markup=build_packet_management_menu())
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:packets:list:"))
    async def cb_packets_list(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            page = max(int((callback.data or "").split(":")[3]), 1)
        except (IndexError, ValueError):
            await callback.answer("无效的页码。", show_alert=True)
            return
        async with session_factory() as session:
            res = await PacketService(session).list_packets(page=page, page_size=PAGE_SIZE)
        total_pages = max(ceil(res.total / PAGE_SIZE), 1)
        lines = [f"📋 红包列表（第 {page}/{total_pages} 页，共 {res.total} 个）"]
        if not res.items:
            lines.append("暂无红包记录。")
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_packet_list_keyboard(
                    packets=res.items,
                    callback_prefix="mgmt:packets:list",
                    page=page,
                    total_pages=total_pages,
                    back_data="mgmt:packets",
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:packet:detail:"))
    async def cb_packet_detail(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            packet_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的红包 ID。", show_alert=True)
            return
        async with session_factory() as session:
            try:
                p = await PacketService(session).get_packet(packet_id)
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        text = (
            "🔍 红包详情\n\n"
            f"红包编号：{p.packet_no}\n"
            f"群组：{p.group_name}\n"
            f"类型：{p.packet_type.value}\n"
            f"创建者：{p.creator_public_display}\n"
            f"资金来源：{p.funding_source_type.value} (#{p.funding_source_id})\n"
            f"红包总积分：{format_points(p.total_points)}\n"
            f"红包份数：{p.total_count}\n"
            f"已领取份数：{p.claimed_count}\n"
            f"剩余份数：{p.total_count - p.claimed_count}\n"
            f"创建时间：{p.created_at.strftime('%Y-%m-%d %H:%M UTC')}\n"
            f"到期时间：{p.expires_at.strftime('%Y-%m-%d %H:%M UTC')}\n"
            f"状态：{p.status.value}"
        )
        if callback.message is not None:
            await callback.message.answer(
                text,
                reply_markup=build_packet_detail_keyboard(
                    p.id,
                    is_scheduled=p.status == PacketStatus.SCHEDULED,
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:packet:claims:"))
    async def cb_packet_claims(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        try:
            packet_id = int(parts[3])
            page = max(int(parts[4]), 1)
        except (IndexError, ValueError):
            await callback.answer("无效的参数。", show_alert=True)
            return
        async with session_factory() as session:
            claims = await ClaimService(session).list_packet_claims(
                packet_id, page=page, page_size=PAGE_SIZE
            )
        total_pages = max(ceil(claims.total / PAGE_SIZE), 1)
        lines = [f"📊 红包 #{packet_id} 领取记录（第 {page}/{total_pages} 页，共 {claims.total} 条）"]
        if not claims.items:
            lines.append("暂无领取记录。")
        else:
            for item in claims.items:
                lines.append(f"• {item.display_text} [{item.claim_status.value}]")
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_packet_claims_pagination_keyboard(
                    packet_id=packet_id,
                    page=page,
                    total_pages=total_pages,
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:packet:cancel:"))
    async def cb_packet_cancel(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            packet_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的红包 ID。", show_alert=True)
            return
        async with session_factory() as session:
            try:
                res = await PacketService(session).cancel_scheduled_packet(
                    packet_id=packet_id,
                    actor_user_id=admin_user_id,
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 定时红包 #{res.packet_id} 已取消，解冻退回 {format_points(res.refunded_points)} 积分。",
                reply_markup=build_packet_management_menu(),
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:packets:anomalies")
    async def cb_packets_anomalies(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        async with session_factory() as session:
            summary = await AlertService().list_alerts(session, operator_id=admin_user_id)
        relevant = [
            a
            for a in summary.items
            if a.alert_code
            in {
                "PACKET_PUBLISH_FAILED",
                "TASK_FAILED",
                "TASK_STALE_LEASE",
                "ROUND_STRANDED",
                "NEXT_ROUND_FAILED",
            }
        ]
        lines = [f"⚠️ 红包与任务异常记录（共 {len(relevant)} 条）"]
        if not relevant:
            lines.append("当前无异常记录。")
        else:
            for item in relevant[:15]:
                lines.append(f"• [{item.severity}] {item.alert_code}: {item.message}")
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines), reply_markup=build_packet_management_menu()
            )
        await callback.answer()

    # ------------------------------------------------------------------ #
    # Welfare Activity Management (Phase 4 - BOT_FLOW.md §2.8)
    # ------------------------------------------------------------------ #
    @router.callback_query(F.data == "mgmt:welfare")
    async def cb_welfare_menu(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        if callback.message is not None:
            await callback.message.answer("🎁 福利活动", reply_markup=build_welfare_menu_keyboard())
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:welfare:list:"))
    async def cb_welfare_list(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            page = max(int((callback.data or "").split(":")[3]), 1)
        except (IndexError, ValueError):
            await callback.answer("无效的页码。", show_alert=True)
            return
        async with session_factory() as session:
            res = await PacketService(session).list_packets(
                packet_type=PacketType.WELFARE,
                page=page,
                page_size=PAGE_SIZE,
            )
        total_pages = max(ceil(res.total / PAGE_SIZE), 1)
        if callback.message is not None:
            await callback.message.answer(
                f"📋 福利红包列表（第 {page}/{total_pages} 页，共 {res.total} 个）",
                reply_markup=build_packet_list_keyboard(
                    packets=res.items,
                    callback_prefix="mgmt:welfare:list",
                    page=page,
                    total_pages=total_pages,
                    back_data="mgmt:welfare",
                ),
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:welfare:create")
    async def cb_welfare_create_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        async with session_factory() as session:
            groups = await GroupService(session).list_groups()
        if not groups:
            await callback.answer("暂无可用群组。", show_alert=True)
            return
        if callback.message is not None:
            await callback.message.answer(
                "请选择要发送福利红包的群组：",
                reply_markup=build_welfare_group_select_keyboard(groups),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:welfare:grp:"))
    async def cb_welfare_select_group(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            group_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的群组 ID。", show_alert=True)
            return
        async with session_factory() as session:
            allowed = await PermissionService(session).check_group_permission(
                group_id,
                admin_user_id,
                GroupPermissionCode.WELFARE_PACKET_CREATE,
            )
            if not allowed:
                await callback.answer("无 WELFARE_PACKET_CREATE 权限。", show_alert=True)
                return
        await state.update_data(group_id=group_id)
        await state.set_state(WelfarePacketStates.waiting_amount)
        if callback.message is not None:
            await callback.message.answer("请输入福利红包总积分（允许两位小数，最小单份 0.01）：")
        await callback.answer()

    @router.message(WelfarePacketStates.waiting_amount)
    async def msg_welfare_amount(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        if await _require_admin_user_id(message.from_user, session_factory) is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        try:
            parsed = parse_decimal_amount(message.text or "", field_name="福利红包积分")
        except AppError as exc:
            await message.answer(f"金额无效：{exc.message}，请重新输入：")
            return
        await state.update_data(total_points=format_points(parsed))
        await state.set_state(WelfarePacketStates.waiting_count)
        await message.answer("请输入福利红包份数：")

    @router.message(WelfarePacketStates.waiting_count)
    async def msg_welfare_count(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        admin_user_id = await _require_admin_user_id(message.from_user, session_factory)
        if admin_user_id is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        raw = (message.text or "").strip()
        if not raw.isascii() or not raw.isdigit() or int(raw) < 1:
            await message.answer("请输入大于等于 1 的整数份数：")
            return
        total_count = int(raw)
        data = await state.get_data()
        group_id = int(data["group_id"])
        total_points = Decimal(str(data["total_points"]))
        token = secrets.token_hex(8)
        await state.update_data(total_count=total_count, confirm_token=token)
        await state.set_state(WelfarePacketStates.confirming)
        await message.answer(
            "🎁 福利红包创建预览（请确认）\n\n"
            f"目标群组：#{group_id}\n"
            f"资金来源：ADMIN_ACCOUNT（操作人 #{admin_user_id} 个人可用积分）\n"
            f"福利红包积分：{format_points(total_points)}\n"
            f"福利红包份数：{total_count}\n"
            "规则提示：豁免群组参与门槛，领取后直接到账用户可用积分不冻结。",
            reply_markup=build_confirm_welfare_keyboard(token),
        )

    @router.callback_query(F.data.startswith("mgmt:welfare:confirm:"))
    async def cb_welfare_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
        bot_manager: Any = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        token = (callback.data or "").split(":")[3]
        data = await state.get_data()
        if data.get("confirm_token") != token:
            await callback.answer("该操作已处理或已取消。", show_alert=True)
            return
        group_id = int(data["group_id"])
        total_points = str(data["total_points"])
        total_count = int(data["total_count"])
        await state.clear()
        async with session_factory() as session:
            try:
                pkt = await PacketService(session, publisher=bot_manager).create_packet(
                    creator_user_id=admin_user_id,
                    group_id=group_id,
                    packet_type=PacketType.WELFARE,
                    total_points=total_points,
                    total_count=total_count,
                    idempotency_key=f"mgmt_welfare:{token}",
                    auto_publish=True,
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                if callback.message is not None:
                    await callback.message.answer(
                        f"❌ 创建失败：{exc.message}",
                        reply_markup=build_welfare_menu_keyboard(),
                    )
                await callback.answer()
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 福利红包已提交：{pkt.packet_no}（状态：{pkt.status.value}）",
                reply_markup=build_welfare_menu_keyboard(),
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:welfare:cancel")
    async def cb_welfare_cancel(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        if callback.message is not None:
            await callback.message.answer(
                "已取消创建福利红包。", reply_markup=build_welfare_menu_keyboard()
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:welfare:stats")
    async def cb_welfare_stats(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        async with session_factory() as session:
            ws = await StatisticsService(session).get_welfare_statistics(
                operator_id=admin_user_id
            )
        text = (
            "📊 福利活动统计\n\n"
            f"福利红包总数：{ws.total_welfare_packets}\n"
            f"定时中：{ws.scheduled_count} | 进行中：{ws.active_count} | 已领完：{ws.completed_count}\n"
            f"已退款：{ws.refunded_count} | 已取消：{ws.cancelled_count} | 发布失败：{ws.publish_failed_count}\n"
            f"发放总额：{format_points(ws.total_points)} | 已领取：{format_points(ws.claimed_points)}\n"
            f"已退回：{format_points(ws.refunded_points)} | 领取人次：{ws.claims_count} / 人数：{ws.participants_count}"
        )
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_welfare_menu_keyboard())
        await callback.answer()

    @router.callback_query(F.data == "mgmt:welfare:schedule")
    async def cb_welfare_schedule_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        async with session_factory() as session:
            groups = await GroupService(session).list_groups()
        if not groups:
            await callback.answer("暂无可用群组。", show_alert=True)
            return
        if callback.message is not None:
            await callback.message.answer(
                "⏰ 请选择要定时发布福利红包的群组：",
                reply_markup=build_scheduled_welfare_group_select_keyboard(groups),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:welfare:sch_grp:"))
    async def cb_welfare_sch_select_group(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            group_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的群组 ID。", show_alert=True)
            return
        async with session_factory() as session:
            allowed = await PermissionService(session).check_group_permission(
                group_id, admin_user_id, GroupPermissionCode.WELFARE_PACKET_CREATE
            )
            if not allowed:
                await callback.answer("无 WELFARE_PACKET_CREATE 权限。", show_alert=True)
                return
        await state.update_data(group_id=group_id)
        await state.set_state(ScheduledWelfareStates.waiting_amount)
        if callback.message is not None:
            await callback.message.answer("请输入定时福利红包总积分（允许两位小数，最小单份 0.01）：")
        await callback.answer()

    @router.message(ScheduledWelfareStates.waiting_amount)
    async def msg_sch_welfare_amount(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        if await _require_admin_user_id(message.from_user, session_factory) is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        try:
            parsed = parse_decimal_amount(message.text or "", field_name="福利红包积分")
        except AppError as exc:
            await message.answer(f"金额无效：{exc.message}，请重新输入：")
            return
        await state.update_data(total_points=format_points(parsed))
        await state.set_state(ScheduledWelfareStates.waiting_count)
        await message.answer("请输入定时福利红包份数：")

    @router.message(ScheduledWelfareStates.waiting_count)
    async def msg_sch_welfare_count(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        if await _require_admin_user_id(message.from_user, session_factory) is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        raw = (message.text or "").strip()
        if not raw.isascii() or not raw.isdigit() or int(raw) < 1:
            await message.answer("请输入大于等于 1 的整数份数：")
            return
        await state.update_data(total_count=int(raw))
        await state.set_state(ScheduledWelfareStates.waiting_delay_minutes)
        await message.answer("请输入延迟发布分钟数（1~10080 分钟）：")

    @router.message(ScheduledWelfareStates.waiting_delay_minutes)
    async def msg_sch_welfare_delay(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        admin_user_id = await _require_admin_user_id(message.from_user, session_factory)
        if admin_user_id is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        raw = (message.text or "").strip()
        if not raw.isascii() or not raw.isdigit() or not (1 <= int(raw) <= 10080):
            await message.answer("请输入 1~10080 之间的整数分钟数：")
            return
        delay_minutes = int(raw)
        data = await state.get_data()
        group_id = int(data["group_id"])
        total_points = Decimal(str(data["total_points"]))
        total_count = int(data["total_count"])
        scheduled_at = datetime.now(UTC) + timedelta(minutes=delay_minutes)
        token = secrets.token_hex(8)
        await state.update_data(
            delay_minutes=delay_minutes,
            scheduled_at_iso=scheduled_at.isoformat(),
            confirm_token=token,
        )
        await state.set_state(ScheduledWelfareStates.confirming)
        await message.answer(
            "⏰ 定时福利红包预览（请确认）\n\n"
            f"目标群组：#{group_id}\n"
            f"资金来源：ADMIN_ACCOUNT（操作人 #{admin_user_id} 个人可用积分，创建时预冻结 SCHEDULED_PACKET_FREEZE）\n"
            f"福利红包积分：{format_points(total_points)}\n"
            f"福利红包份数：{total_count}\n"
            f"计划发布时间：{scheduled_at.strftime('%Y-%m-%d %H:%M UTC')}（{delay_minutes} 分钟后）\n"
            "规则提示：取消或发布失败将全额解冻退回原出资账户。",
            reply_markup=build_confirm_scheduled_welfare_keyboard(token),
        )

    @router.callback_query(F.data.startswith("mgmt:welfare:sch_confirm:"))
    async def cb_welfare_sch_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
        bot_manager: Any = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        token = (callback.data or "").split(":")[3]
        data = await state.get_data()
        if data.get("confirm_token") != token:
            await callback.answer("该操作已处理或已取消。", show_alert=True)
            return
        group_id = int(data["group_id"])
        total_points = str(data["total_points"])
        total_count = int(data["total_count"])
        scheduled_at = datetime.fromisoformat(str(data["scheduled_at_iso"]))
        await state.clear()
        async with session_factory() as session:
            try:
                pkt = await PacketService(session, publisher=bot_manager).create_packet(
                    creator_user_id=admin_user_id,
                    group_id=group_id,
                    packet_type=PacketType.WELFARE,
                    total_points=total_points,
                    total_count=total_count,
                    scheduled_at=scheduled_at,
                    idempotency_key=f"mgmt_sch_welfare:{token}",
                    auto_publish=False,
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                if callback.message is not None:
                    await callback.message.answer(
                        f"❌ 创建失败：{exc.message}",
                        reply_markup=build_welfare_menu_keyboard(),
                    )
                await callback.answer()
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 定时福利红包已创建并预冻结资金：{pkt.packet_no}（状态：{pkt.status.value}）",
                reply_markup=build_welfare_menu_keyboard(),
            )
        await callback.answer()

    # ------------------------------------------------------------------ #
    # Gift Round Management (Phase 5 - BOT_FLOW.md §2.7 / GIFT_ROUND_RULES.md)
    # ------------------------------------------------------------------ #
    @router.callback_query(F.data.startswith("mgmt:rounds:list:"))
    async def cb_rounds_list(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            page = max(int((callback.data or "").split(":")[3]), 1)
        except (IndexError, ValueError):
            await callback.answer("无效的页码。", show_alert=True)
            return
        async with session_factory() as session:
            res = await RoundService(session).list_rounds(page=page, page_size=PAGE_SIZE)
        total_pages = max(ceil(res.total / PAGE_SIZE), 1)
        lines = [f"🎁 礼包轮次列表（第 {page}/{total_pages} 页，共 {res.total} 轮）"]
        if not res.items:
            lines.append("暂无礼包轮次记录。")
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_round_list_keyboard(
                    rounds=res.items,
                    page=page,
                    total_pages=total_pages,
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:round:detail:"))
    async def cb_round_detail(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            round_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的轮次 ID。", show_alert=True)
            return
        async with session_factory() as session:
            try:
                r = await RoundService(session).get_round(round_id)
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        best_line = r.best_display_text if r.best_display_text else "暂未产生"
        text = (
            "🎁 礼包轮次详情\n\n"
            f"轮次编号：{r.round_no}\n"
            f"红包编号：{r.packet_no} | 群组：{r.group_name}\n"
            f"总额：{format_points(r.total_amount)} | 领取进度：{r.claimed_count}/{r.total_count}\n"
            f"轮次状态（round_status）：{r.round_status.value}\n"
            f"下一轮申请状态（next_round_status）：{r.next_round_status.value}\n"
            f"锁定触发：{r.lock_trigger_type.value if r.lock_trigger_type else '未锁定'}\n"
            f"上一轮 ID：{r.parent_round_id or '无'} | 下一轮 ID：{r.next_round_id or '无'}\n"
            f"到期时间：{r.expires_at.strftime('%Y-%m-%d %H:%M UTC')}\n\n"
            f"{best_line}"
        )
        if callback.message is not None:
            await callback.message.answer(
                text,
                reply_markup=build_round_detail_keyboard(
                    r.id,
                    is_active=(r.round_status == RoundStatus.ACTIVE),
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:round:lock:"))
    async def cb_round_lock(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bot_manager: Any = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            round_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的轮次 ID。", show_alert=True)
            return
        async with session_factory() as session:
            try:
                r = await RoundService(
                    session,
                    publisher=bot_manager,
                    offer_notifier=bot_manager,
                ).early_lock_round(
                    round_id=round_id,
                    actor_user_id=admin_user_id,
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        if callback.message is not None:
            await callback.message.answer(
                f"🔒 轮次 {r.round_no} 已提前锁定并结算\n"
                f"轮次状态：{r.round_status.value} | 下一轮状态：{r.next_round_status.value}\n"
                f"{r.best_display_text or ''}",
                reply_markup=build_round_detail_keyboard(r.id, is_active=False),
            )
        await callback.answer("已提前锁定。")

    # ------------------------------------------------------------------ #
    # Phase 6: Restricted Staff Menu (strictly scoped to own staff/groups)
    # ------------------------------------------------------------------ #
    @router.callback_query(F.data == "staff:home")
    async def cb_staff_home(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        staff = await _require_active_staff(callback.from_user, session_factory)
        if staff is None:
            await callback.answer("无权限访问工作人员菜单。", show_alert=True)
            return
        await state.clear()
        if callback.message is not None:
            await callback.message.answer(
                "👨‍💼 工作人员工作台（受限菜单）\n仅可访问您已授权群组的数据、专属邀请链接与个人礼包资金账户。",
                reply_markup=build_staff_restricted_menu(),
            )
        await callback.answer()

    @router.callback_query(F.data == "staff:fund")
    async def cb_staff_fund(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        staff = await _require_active_staff(callback.from_user, session_factory)
        if staff is None:
            await callback.answer("无权限访问工作人员菜单。", show_alert=True)
            return
        async with session_factory() as session:
            summary = await StaffService(session).get_staff_fund_summary(
                staff.id, actor_user_id=staff.user_id
            )
            recs = await StaffService(session).list_staff_fund_records(
                staff.id, actor_user_id=staff.user_id, page=1, page_size=5
            )
        lines = [
            "💰 我的礼包资金账户",
            f"可用余额：{format_points(summary.available_balance)}",
            f"冻结余额：{format_points(summary.frozen_balance)}",
            f"账户总额：{format_points(summary.total_balance)}",
            "",
            "最近 5 条流水：",
        ]
        if not recs.items:
            lines.append("暂无流水。")
        else:
            for item in recs.items:
                sign = "+" if item.amount > 0 else ""
                lines.append(
                    f"• [{item.record_type.value}] {sign}{format_points(item.amount)} "
                    f"| 可用：{format_points(item.available_after)}"
                )
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines), reply_markup=build_staff_back_home_keyboard()
            )
        await callback.answer()

    @router.callback_query(F.data == "staff:invites")
    async def cb_staff_invites(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        staff = await _require_active_staff(callback.from_user, session_factory)
        if staff is None:
            await callback.answer("无权限访问工作人员菜单。", show_alert=True)
            return
        async with session_factory() as session:
            res = await InvitationService(session).list_links(
                actor_user_id=staff.user_id,
                staff_id=staff.id,
                ensure_for_staff=True,
                page=1,
                page_size=20,
            )
        lines = ["🔗 我的专属邀请链接（按授权群组隔离）"]
        if not res.items:
            lines.append("暂未分配有效绑定群组的互动 Bot。")
        else:
            for item in res.items:
                lines.append(
                    f"• {item.group_name}（@{item.bot_username}）\n"
                    f"  链接：{item.deep_link_url}\n"
                    f"  访问：{item.visits_count} | 新增归属：{item.attributions_count}"
                )
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines), reply_markup=build_staff_back_home_keyboard()
            )
        await callback.answer()

    @router.callback_query(F.data == "staff:stats")
    async def cb_staff_stats(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        staff = await _require_active_staff(callback.from_user, session_factory)
        if staff is None:
            await callback.answer("无权限访问工作人员菜单。", show_alert=True)
            return
        async with session_factory() as session:
            st = await StaffService(session).get_staff_statistics(
                staff_id=staff.id,
                actor_user_id=staff.user_id,
                sync_snapshot=True,
            )
        lines = [
            "📊 我的群组运营统计（仅限授权范围）",
            f"邀请访问：{st.total_invite_visits} | 有效新增：{st.total_new_users}",
            f"互动活跃：{st.total_interaction_active_users} | 服务活跃：{st.total_service_active_users}",
            f"红包数量：{st.total_packets} | 参与人数：{st.total_packet_participants}",
        ]
        for g in st.groups:
            lines.append(
                f"• {g.group_name}：访问 {g.invite_visits_count} / 新增 {g.new_users_count} "
                f"/ 互动活跃 {g.interaction_active_users_count} / 服务活跃 {g.service_active_users_count} "
                f"/ 红包 {g.packets_count}"
            )
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines), reply_markup=build_staff_back_home_keyboard()
            )
        await callback.answer()

    @router.callback_query(F.data == "staff:reviews")
    async def cb_staff_reviews(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        staff = await _require_active_staff(callback.from_user, session_factory)
        if staff is None:
            await callback.answer("无权限访问工作人员菜单。", show_alert=True)
            return
        async with session_factory() as session:
            res = await StaffService(session).list_reward_reviews(
                actor_user_id=staff.user_id,
                staff_id=staff.id,
                page=1,
                page_size=10,
            )
        lines = ["📝 我的奖励人工审核记录（无自动分佣）"]
        if not res.items:
            lines.append("暂无审核记录。")
        else:
            for r in res.items:
                lines.append(
                    f"• #{r.id} {r.period_start}~{r.period_end} | "
                    f"建议积分：{format_points(r.reward_points)} | 状态：{r.review_status.value}"
                )
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines), reply_markup=build_staff_back_home_keyboard()
            )
        await callback.answer()

    # ------------------------------------------------------------------ #
    # Phase 6: Admin Staff Management (BOT_FLOW.md §2.6)
    # ------------------------------------------------------------------ #
    @router.callback_query(F.data == "mgmt:staff")
    async def cb_mgmt_staff_menu(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        if callback.message is not None:
            await callback.message.answer(
                "👨‍💼 工作人员管理", reply_markup=build_staff_management_menu()
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:staff:list:"))
    async def cb_mgmt_staff_list(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            page = max(int((callback.data or "").split(":")[3]), 1)
        except (IndexError, ValueError):
            await callback.answer("无效的页码。", show_alert=True)
            return
        async with session_factory() as session:
            res = await StaffService(session).list_staff(
                operator_id=admin_user_id, page=page, page_size=PAGE_SIZE
            )
        total_pages = max(ceil(res.total / PAGE_SIZE), 1)
        lines = [f"📋 工作人员列表（第 {page}/{total_pages} 页，共 {res.total} 名）"]
        if not res.items:
            lines.append("暂无工作人员记录。")
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_staff_list_keyboard(
                    staff_items=res.items, page=page, total_pages=total_pages
                ),
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:staff:add")
    async def cb_mgmt_staff_add_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        await state.set_state(AddStaffStates.waiting_telegram_id)
        if callback.message is not None:
            await callback.message.answer("请输入要设为工作人员的用户 Telegram ID：")
        await callback.answer()

    @router.message(AddStaffStates.waiting_telegram_id)
    async def msg_mgmt_staff_add_tgid(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
    ) -> None:
        if message.chat.type != "private":
            return
        admin_user_id = await _require_admin_user_id(message.from_user, session_factory)
        if admin_user_id is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        raw = (message.text or "").strip()
        if not raw.isascii() or not raw.isdigit() or int(raw) <= 0:
            await message.answer("请输入有效的正整数 Telegram ID：")
            return
        await state.clear()
        async with session_factory() as session:
            try:
                st = await StaffService(session).add_staff(
                    operator_id=admin_user_id,
                    telegram_user_id=int(raw),
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                await message.answer(
                    f"❌ 添加失败：{exc.message}", reply_markup=build_staff_management_menu()
                )
                return
        await message.answer(
            f"✅ 工作人员 #{st.id}（TG {st.telegram_user_id}）已就绪。\n"
            f"礼包资金可用余额：{format_points(st.fund_account.available_balance)}",
            reply_markup=build_staff_detail_keyboard(
                st.id, is_active=(st.staff_status == StaffStatus.ACTIVE)
            ),
        )

    @router.callback_query(F.data.startswith("mgmt:staff:detail:"))
    async def cb_mgmt_staff_detail(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            staff_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的工作人员 ID。", show_alert=True)
            return
        await state.clear()
        async with session_factory() as session:
            try:
                st = await StaffService(session).get_staff_detail(
                    staff_id, actor_user_id=admin_user_id
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        assign_lines = (
            [
                f"  • @{a.bot_username} ({a.assignment_role.value}) → {a.group_name or '未绑群'}"
                for a in st.assignments
            ]
            if st.assignments
            else ["  暂无分配"]
        )
        text = (
            f"👨‍💼 工作人员详情 #{st.id}\n\n"
            f"Telegram ID：{st.telegram_user_id}\n"
            f"姓名：{st.first_name or '未设置'}\n"
            f"状态：{st.staff_status.value}\n"
            f"礼包资金可用：{format_points(st.fund_account.available_balance)}\n"
            f"礼包资金冻结：{format_points(st.fund_account.frozen_balance)}\n"
            "已分配 Bot：\n" + "\n".join(assign_lines)
        )
        if callback.message is not None:
            await callback.message.answer(
                text,
                reply_markup=build_staff_detail_keyboard(
                    st.id, is_active=(st.staff_status == StaffStatus.ACTIVE)
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:staff:toggle:"))
    async def cb_mgmt_staff_toggle(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            staff_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的工作人员 ID。", show_alert=True)
            return
        async with session_factory() as session:
            svc = StaffService(session)
            try:
                cur = await svc.get_staff_detail(staff_id, actor_user_id=admin_user_id)
                next_status = (
                    StaffStatus.INACTIVE
                    if cur.staff_status == StaffStatus.ACTIVE
                    else StaffStatus.ACTIVE
                )
                updated = await svc.update_staff_status(
                    staff_id=staff_id,
                    staff_status=next_status,
                    operator_id=admin_user_id,
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 工作人员 #{updated.id} 状态已更新为：{updated.staff_status.value}",
                reply_markup=build_staff_detail_keyboard(
                    updated.id, is_active=(updated.staff_status == StaffStatus.ACTIVE)
                ),
            )
        await callback.answer()

    @router.callback_query(
        F.data.startswith("mgmt:staff:alloc:") | F.data.startswith("mgmt:staff:reclaim:")
    )
    async def cb_mgmt_staff_fund_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        op = parts[2]  # alloc | reclaim
        try:
            staff_id = int(parts[3])
        except (IndexError, ValueError):
            await callback.answer("无效的工作人员 ID。", show_alert=True)
            return
        await state.clear()
        await state.update_data(staff_id=staff_id, fund_op=op)
        await state.set_state(StaffFundOpStates.waiting_amount)
        label = "划拨" if op == "alloc" else "回收（仅限可用余额）"
        if callback.message is not None:
            await callback.message.answer(
                f"请输入工作人员 #{staff_id} 礼包资金{label}金额（大于 0，最多两位小数）："
            )
        await callback.answer()

    @router.message(StaffFundOpStates.waiting_amount)
    async def msg_mgmt_staff_fund_amount(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        if await _require_admin_user_id(message.from_user, session_factory) is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        try:
            parsed = parse_decimal_amount(message.text or "", field_name="金额")
        except AppError as exc:
            await message.answer(f"金额无效：{exc.message}，请重新输入：")
            return
        await state.update_data(amount=format_points(parsed))
        await state.set_state(StaffFundOpStates.waiting_reason)
        await message.answer("请输入操作原因（必填）：")

    @router.message(StaffFundOpStates.waiting_reason)
    async def msg_mgmt_staff_fund_reason(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        if await _require_admin_user_id(message.from_user, session_factory) is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        reason = (message.text or "").strip()
        if not reason:
            await message.answer("操作原因不能为空，请重新输入：")
            return
        data = await state.get_data()
        staff_id = int(data["staff_id"])
        op = str(data["fund_op"])
        amount = str(data["amount"])
        token = secrets.token_hex(8)
        await state.update_data(reason=reason, confirm_token=token)
        await state.set_state(StaffFundOpStates.confirming)
        label = "划拨" if op == "alloc" else "回收"
        await message.answer(
            f"💰 工作人员 #{staff_id} 礼包资金{label}预览\n金额：{amount}\n原因：{reason}\n请确认：",
            reply_markup=build_confirm_staff_op_keyboard(
                f"mgmt:staff:fund_confirm:{token}", staff_id=staff_id
            ),
        )

    @router.callback_query(F.data.startswith("mgmt:staff:fund_confirm:"))
    async def cb_mgmt_staff_fund_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        token = (callback.data or "").split(":")[3]
        data = await state.get_data()
        if data.get("confirm_token") != token:
            await callback.answer("该操作已处理或已取消。", show_alert=True)
            return
        staff_id = int(data["staff_id"])
        op = str(data["fund_op"])
        amount = Decimal(str(data["amount"])).quantize(TWO_PLACES)
        reason = str(data["reason"])
        await state.clear()
        async with session_factory() as session:
            svc = StaffFundService(session)
            try:
                if op == "alloc":
                    res = await svc.allocate_funds(
                        staff_id=staff_id,
                        amount=amount,
                        operator_id=admin_user_id,
                        reason=reason,
                        idempotency_key=f"bot_staff_alloc:{token}",
                        source_info={"channel": "management_bot", "bot_id": bot_id},
                    )
                else:
                    res = await svc.reclaim_funds(
                        staff_id=staff_id,
                        amount=amount,
                        operator_id=admin_user_id,
                        reason=reason,
                        idempotency_key=f"bot_staff_reclaim:{token}",
                        source_info={"channel": "management_bot", "bot_id": bot_id},
                    )
            except AppError as exc:
                if callback.message is not None:
                    await callback.message.answer(
                        f"❌ 操作失败：{exc.message}",
                        reply_markup=build_staff_detail_keyboard(staff_id, is_active=True),
                    )
                await callback.answer()
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 操作成功（流水号：{res.record.record_no}）\n"
                f"当前可用余额：{format_points(res.account.available_balance)}\n"
                f"当前冻结余额：{format_points(res.account.frozen_balance)}",
                reply_markup=build_staff_detail_keyboard(staff_id, is_active=True),
            )
        await callback.answer()

    @router.callback_query(
        F.data.in_({"mgmt:staff:assign:primary", "mgmt:staff:assign:assistant"})
    )
    async def cb_mgmt_staff_assign_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        role = (callback.data or "").split(":")[3]
        async with session_factory() as session:
            bots = await BotService(session).list_bots(bot_type=BotType.GROUP_INTERACTION)
        if not bots:
            await callback.answer("暂无群互动 Bot。", show_alert=True)
            return
        if callback.message is not None:
            await callback.message.answer(
                f"请选择要分配{'主要负责人' if role == 'primary' else '协助人员'}的群互动 Bot：",
                reply_markup=build_staff_bot_select_keyboard(bots, role=role),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:staff:assign_bot:"))
    async def cb_mgmt_staff_assign_bot(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        role = parts[3]
        bot_id = int(parts[4])
        async with session_factory() as session:
            res = await StaffService(session).list_staff(
                operator_id=admin_user_id, status=StaffStatus.ACTIVE, page=1, page_size=20
            )
        if not res.items:
            await callback.answer("暂无有效工作人员。", show_alert=True)
            return
        if callback.message is not None:
            await callback.message.answer(
                f"请选择要分配至 Bot #{bot_id} 的工作人员：",
                reply_markup=build_staff_pick_for_bot_keyboard(
                    res.items, role=role, bot_id=bot_id
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:staff:assign_pick:"))
    async def cb_mgmt_staff_assign_pick(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        role_str = parts[3]
        target_bot_id = int(parts[4])
        staff_id = int(parts[5])
        role = (
            AssignmentRole.PRIMARY if role_str == "primary" else AssignmentRole.ASSISTANT
        )
        async with session_factory() as session:
            try:
                item = await StaffService(session).assign_bot_staff(
                    bot_id=target_bot_id,
                    staff_id=staff_id,
                    assignment_role=role,
                    operator_id=admin_user_id,
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 分配成功：@{item.bot_username} ← {item.staff_display_name}（{item.assignment_role.value}）",
                reply_markup=build_staff_management_menu(),
            )
        await callback.answer()

    @router.callback_query(
        F.data.startswith("mgmt:staff:invites:") | F.data.startswith("mgmt:staff:links_one:")
    )
    async def cb_mgmt_staff_invites(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        staff_filter: int | None = int(parts[3]) if parts[2] == "links_one" else None
        page = 1 if staff_filter is not None else max(int(parts[3]), 1)
        async with session_factory() as session:
            res = await InvitationService(session).list_links(
                actor_user_id=admin_user_id,
                staff_id=staff_filter,
                page=page,
                page_size=PAGE_SIZE,
            )
        lines = [f"🔗 邀请链接列表（共 {res.total} 条）"]
        if not res.items:
            lines.append("暂无邀请链接。")
        else:
            for item in res.items:
                lines.append(
                    f"• 工作人员 #{item.staff_id} | {item.group_name}\n"
                    f"  {item.deep_link_url} | 访问 {item.visits_count} / 新增 {item.attributions_count}"
                )
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines), reply_markup=build_staff_management_menu()
            )
        await callback.answer()

    @router.callback_query(
        F.data.startswith("mgmt:staff:stats:") | F.data.startswith("mgmt:staff:stats_one:")
    )
    async def cb_mgmt_staff_stats(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        async with session_factory() as session:
            svc = StaffService(session)
            if parts[2] == "stats_one":
                staff_id = int(parts[3])
                st = await svc.get_staff_statistics(
                    staff_id=staff_id, actor_user_id=admin_user_id
                )
                text = (
                    f"📊 工作人员 #{staff_id} 绩效统计\n"
                    f"邀请访问：{st.total_invite_visits} | 有效新增：{st.total_new_users}\n"
                    f"互动活跃：{st.total_interaction_active_users} | 服务活跃：{st.total_service_active_users}\n"
                    f"红包数量：{st.total_packets} | 参与人数：{st.total_packet_participants}"
                )
            else:
                listing = await svc.list_staff(operator_id=admin_user_id, page=1, page_size=5)
                lines = ["📊 工作人员绩效概览"]
                if not listing.items:
                    lines.append("暂无工作人员。")
                for item in listing.items:
                    st = await svc.get_staff_statistics(
                        staff_id=item.id, actor_user_id=admin_user_id
                    )
                    lines.append(
                        f"• #{item.id} {item.first_name or item.telegram_user_id} | "
                        f"访问 {st.total_invite_visits} / 新增 {st.total_new_users} / "
                        f"活跃 {st.total_active_users} / 红包 {st.total_packets}"
                    )
                text = "\n".join(lines)
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_staff_management_menu())
        await callback.answer()

    # ------------------------------------------------------------------ #
    # Phase 7: Operational Statistics, Reconciliation & Alerts
    # ------------------------------------------------------------------ #
    @router.callback_query(F.data == "mgmt:stats")
    async def cb_mgmt_stats_menu(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        if callback.message is not None:
            await callback.message.answer(
                "📊 数据统计与监控中心", reply_markup=build_stats_menu_keyboard()
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:stats:overview")
    async def cb_mgmt_stats_overview(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        async with session_factory() as session:
            st = await StatisticsService(session).get_platform_statistics(
                operator_id=admin_user_id
            )
        text = (
            "📈 全平台运营统计总览\n\n"
            f"用户：总数 {st.users.total_users}（新增 {st.users.new_users} | 冻结 {st.users.frozen_users}）\n"
            f"双活跃：互动活跃 {st.users.interaction_active_users} | 服务活跃 {st.users.service_active_users}\n"
            f"用户积分：可用 {format_points(st.users.total_available_points)} | "
            f"冻结 {format_points(st.users.total_frozen_points)} | 合计 {format_points(st.users.total_user_points)}\n\n"
            f"红包：总数 {st.packets.total_packets}（普通 {st.packets.normal_packets} / 福利 {st.packets.welfare_packets} / 定时 {st.packets.scheduled_packets}）\n"
            f"发布：成功 {st.packets.published_success_packets} / 失败 {st.packets.publish_failed_packets} / 取消 {st.packets.cancelled_packets}\n"
            f"账本核对：发放 {format_points(st.packets.ledger_distributed_points)} | 退款 {format_points(st.packets.ledger_refunded_points)}\n\n"
            f"轮次：总 {st.rounds.total_rounds}（进行中 {st.rounds.active_rounds} / 已完成 {st.rounds.completed_rounds} / 滞留 {st.rounds.stranded_rounds}）\n"
            f"群组/Bot：群组 {st.groups.active_groups}/{st.groups.total_groups} | Bot {st.groups.active_bots}/{st.groups.total_bots}（异常 {st.groups.error_bots}）\n"
            f"工作人员：{st.staff.active_staff}/{st.staff.total_staff} | 邀请访问 {st.staff.total_invite_visits} / 归属新用户 {st.staff.total_attributed_users}\n"
            f"礼包资金：可用 {format_points(st.staff.total_staff_fund_available)} | 冻结 {format_points(st.staff.total_staff_fund_frozen)}"
        )
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_stats_back_keyboard())
        await callback.answer()

    @router.callback_query(F.data == "mgmt:stats:groups")
    async def cb_mgmt_stats_groups(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        async with session_factory() as session:
            st = await StatisticsService(session).get_platform_statistics(
                operator_id=admin_user_id
            )
        lines = [f"🏘 群组运营统计（共 {len(st.group_breakdown)} 个）"]
        if not st.group_breakdown:
            lines.append("暂无群组数据。")
        for g in st.group_breakdown[:15]:
            lines.append(
                f"• #{g.group_id} {g.group_name} | 红包 {g.packets_count} | "
                f"参与 {g.packet_participants_count} | 互动活跃 {g.interaction_active_users} | "
                f"总积分 {format_points(g.total_packet_points)}"
            )
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines), reply_markup=build_stats_back_keyboard()
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:stats:welfare")
    async def cb_mgmt_stats_welfare(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        async with session_factory() as session:
            ws = await StatisticsService(session).get_welfare_statistics(
                operator_id=admin_user_id
            )
        text = (
            "🎁 福利活动统计\n\n"
            f"总数：{ws.total_welfare_packets} | 定时中：{ws.scheduled_count} | 进行中：{ws.active_count}\n"
            f"已完成：{ws.completed_count} | 已退款：{ws.refunded_count} | 已取消：{ws.cancelled_count} | 失败：{ws.publish_failed_count}\n"
            f"总积分：{format_points(ws.total_points)} | 已领：{format_points(ws.claimed_points)} | 已退：{format_points(ws.refunded_points)}\n"
            f"领取人次：{ws.claims_count} | 参与人数：{ws.participants_count}"
        )
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_stats_back_keyboard())
        await callback.answer()

    @router.callback_query(F.data == "mgmt:stats:reconcile")
    async def cb_mgmt_stats_reconcile(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        async with session_factory() as session:
            rec = await StatisticsService(session).check_ledger_reconciliation(
                operator_id=admin_user_id
            )
        status_label = "✅ 一致（无差异）" if rec.is_consistent else f"❌ 发现 {len(rec.issues)} 项差异"
        lines = [
            f"账本一致性对账：{status_label}",
            f"用户账户：{rec.checked_user_accounts}（异常 {rec.mismatched_user_accounts}）",
            f"工作人员资金账户：{rec.checked_staff_accounts}（异常 {rec.mismatched_staff_accounts}）",
            f"红包：{rec.checked_packets}（异常 {rec.mismatched_packets}）",
            f"轮次：{rec.checked_rounds}（异常 {rec.mismatched_rounds}）",
        ]
        for issue in rec.issues[:10]:
            lines.append(f"• [{issue.category}] {issue.message}")
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines), reply_markup=build_stats_back_keyboard()
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:stats:alerts")
    async def cb_mgmt_stats_alerts(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        async with session_factory() as session:
            summary = await AlertService().list_alerts(session, operator_id=admin_user_id)
        lines = [
            f"⚠️ 平台异常告警（共 {summary.total_alerts} 条 | CRITICAL {summary.critical_count} / WARNING {summary.warning_count}）"
        ]
        if not summary.items:
            lines.append("当前系统运行正常，无异常告警。")
        for item in summary.items[:15]:
            lines.append(f"• [{item.severity}] {item.alert_code}: {item.message}")
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines), reply_markup=build_stats_back_keyboard()
            )
        await callback.answer()

    # ------------------------------------------------------------------ #
    # Phase 7: System Settings & Persistent Task Recovery
    # ------------------------------------------------------------------ #
    @router.callback_query(F.data == "mgmt:settings")
    async def cb_mgmt_settings_menu(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        async with session_factory() as session:
            settings_list = await AuditService(session).list_system_settings(
                operator_id=admin_user_id
            )
            max_asst = 5
            for item in settings_list.items:
                if item.setting_key == MAX_ASSISTANTS_SETTING_KEY:
                    max_asst = int(item.setting_value.get("value", 5))
            tasks_res = await TaskRecoveryService(
                session_factory=session_factory
            ).list_tasks(session, operator_id=admin_user_id, page=1, page_size=1)
        text = (
            "⚙️ 系统设置与任务调度\n\n"
            f"每群互动 Bot 协助人员上限：{max_asst} 名\n"
            f"持久化定时任务总数：{tasks_res.total}"
        )
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_settings_menu_keyboard())
        await callback.answer()

    @router.callback_query(F.data == "mgmt:settings:edit_max_assistants")
    async def cb_mgmt_settings_edit_max_asst(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        await state.set_state(SystemSettingStates.waiting_max_assistants)
        if callback.message is not None:
            await callback.message.answer("请输入新的协助人员上限（0~50 的整数）：")
        await callback.answer()

    @router.message(SystemSettingStates.waiting_max_assistants)
    async def msg_mgmt_settings_max_asst(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
    ) -> None:
        if message.chat.type != "private":
            return
        admin_user_id = await _require_admin_user_id(message.from_user, session_factory)
        if admin_user_id is None:
            await state.clear()
            await message.answer("无权限访问管理后台。")
            return
        raw = (message.text or "").strip()
        if not raw.isascii() or not raw.isdigit() or not (0 <= int(raw) <= 50):
            await message.answer("请输入 0~50 之间的整数：")
            return
        val = int(raw)
        await state.clear()
        async with session_factory() as session:
            await AuditService(session).upsert_system_setting(
                setting_key=MAX_ASSISTANTS_SETTING_KEY,
                setting_value={"value": val},
                operator_id=admin_user_id,
                source_info={"channel": "management_bot", "bot_id": bot_id},
            )
        await message.answer(
            f"✅ 已将 max_assistants_per_bot 更新为 {val} 并记录审计日志。",
            reply_markup=build_settings_menu_keyboard(),
        )

    @router.callback_query(F.data.startswith("mgmt:settings:tasks:"))
    async def cb_mgmt_settings_tasks(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            page = max(int((callback.data or "").split(":")[3]), 1)
        except (IndexError, ValueError):
            await callback.answer("无效的页码。", show_alert=True)
            return
        async with session_factory() as session:
            res = await TaskRecoveryService(session_factory=session_factory).list_tasks(
                session, operator_id=admin_user_id, page=page, page_size=PAGE_SIZE
            )
        total_pages = max(ceil(res.total / PAGE_SIZE), 1)
        lines = [f"⏰ 定时任务列表（第 {page}/{total_pages} 页，共 {res.total} 条）"]
        if not res.items:
            lines.append("暂无定时任务记录。")
        for t in res.items:
            lines.append(
                f"• #{t.id} [{t.task_status}] {t.task_type} (ref={t.reference_id}, retry={t.retry_count}/{t.max_retries})"
            )
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_tasks_list_keyboard(
                    tasks=res.items, page=page, total_pages=total_pages
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:settings:task_retry:"))
    async def cb_mgmt_settings_task_retry(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            task_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的任务 ID。", show_alert=True)
            return
        async with session_factory() as session:
            try:
                task = await TaskRecoveryService(
                    session_factory=session_factory
                ).retry_failed_task(
                    session,
                    task_id=task_id,
                    operator_id=admin_user_id,
                    source_info={"channel": "management_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 任务 #{task.id} 已重置为 PENDING 等待重新执行。",
                reply_markup=build_settings_menu_keyboard(),
            )
        await callback.answer()

    @router.callback_query(F.data == "mgmt:settings:recover")
    async def cb_mgmt_settings_recover(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bot_manager: Any = None,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        report = await TaskRecoveryService(
            session_factory=session_factory,
            publisher=bot_manager,
            offer_notifier=bot_manager,
        ).run_recovery_sweep(
            worker_id=f"mgmt-bot-{admin_user_id}",
            operator_id=admin_user_id,
            source_info={"channel": "management_bot", "bot_id": bot_id},
        )
        text = (
            "🔄 任务与滞留状态恢复完成\n\n"
            f"回收租约超时任务：{report.stale_tasks_reclaimed}\n"
            f"红包任务：认领 {report.packet_tasks_claimed} / 完成 {report.packet_tasks_completed} / 失败 {report.packet_tasks_failed}\n"
            f"轮次任务：认领 {report.round_tasks_claimed} / 完成 {report.round_tasks_completed} / 失败 {report.round_tasks_failed}\n"
            f"滞留红包：发现 {report.stranded_packets_found} / 恢复 {report.stranded_packets_recovered} / 失败 {report.stranded_packets_failed}\n"
            f"滞留轮次：发现 {report.stranded_rounds_found} / 恢复 {report.stranded_rounds_recovered} / 失败 {report.stranded_rounds_failed}"
        )
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_settings_menu_keyboard())
        await callback.answer()

    # ------------------------------------------------------------------ #
    # Phase 7: Audit Logs
    # ------------------------------------------------------------------ #
    @router.callback_query(
        (F.data == "mgmt:audit") | F.data.startswith("mgmt:audit:list:")
    )
    async def cb_mgmt_audit_list(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        raw = callback.data or ""
        page = 1
        if raw.startswith("mgmt:audit:list:"):
            try:
                page = max(int(raw.split(":")[3]), 1)
            except (IndexError, ValueError):
                await callback.answer("无效的页码。", show_alert=True)
                return
        async with session_factory() as session:
            res = await AuditService(session).list_audit_logs(
                operator_id=admin_user_id, page=page, page_size=PAGE_SIZE
            )
        total_pages = max(ceil(res.total / PAGE_SIZE), 1)
        lines = [f"📝 操作审计日志（第 {page}/{total_pages} 页，共 {res.total} 条）"]
        if not res.items:
            lines.append("暂无审计日志。")
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_audit_list_keyboard(
                    logs=res.items, page=page, total_pages=total_pages
                ),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("mgmt:audit:detail:"))
    async def cb_mgmt_audit_detail(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        admin_user_id = await _require_admin_user_id(callback.from_user, session_factory)
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        try:
            log_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的日志 ID。", show_alert=True)
            return
        async with session_factory() as session:
            try:
                log = await AuditService(session).get_audit_log(
                    log_id, operator_id=admin_user_id
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        before_str = (
            json.dumps(log.before_data, ensure_ascii=False)
            if log.before_data is not None
            else "无"
        )
        after_str = (
            json.dumps(log.after_data, ensure_ascii=False)
            if log.after_data is not None
            else "无"
        )
        text = (
            f"📝 审计日志详情 #{log.id}\n\n"
            f"操作类型：{log.action_type}\n"
            f"操作人 ID：{log.operator_id or 'SYSTEM'}\n"
            f"目标对象：{log.target_type}:{log.target_id}\n"
            f"关联流水 ID：{log.transaction_id or '无'}\n"
            f"时间：{log.created_at.strftime('%Y-%m-%d %H:%M:%S UTC')}\n"
            f"修改前：{before_str}\n"
            f"修改后：{after_str}"
        )
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_audit_back_keyboard())
        await callback.answer()

    return router

