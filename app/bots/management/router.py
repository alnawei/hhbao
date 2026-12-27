"""Management Bot router handling admin-only platform management flows (BOT_FLOW.md §2)."""

from decimal import Decimal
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
    build_bot_management_menu,
    build_confirm_add_bot_keyboard,
    build_confirm_operation_keyboard,
    build_group_management_menu,
    build_management_main_menu,
    build_user_detail_keyboard,
    build_user_list_keyboard,
    build_user_management_menu,
    build_user_records_pagination_keyboard,
)
from app.core.exceptions import AppError
from app.models.enums import AdminPermissionCode, BotType, UserStatus
from app.schemas.user import UserDetailResponse
from app.services.bot_service import BotService
from app.services.group_service import GroupService
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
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

    @router.message(Command("start", "menu"))
    async def cmd_start(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        admin_user_id = await _require_admin_user_id(message.from_user, session_factory)
        if admin_user_id is None:
            await message.answer("无权限访问管理后台。")
            return
        await state.clear()
        await message.answer("🏠 管理后台", reply_markup=build_management_main_menu())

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
        else:
            lines = ["📋 群组列表"]
            for g in groups:
                bot_label = (
                    f"@{g.interaction_bot_username}" if g.interaction_bot_username else "未绑定"
                )
                lines.append(
                    f"#{g.id} {g.group_name} ({g.telegram_chat_id}) | Bot：{bot_label} | {g.status.value}"
                )
            text = "\n".join(lines)
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_group_management_menu())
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

    @router.callback_query(
        F.data.in_(
            {
                "mgmt:staff",
                "mgmt:packets",
                "mgmt:welfare",
                "mgmt:stats",
                "mgmt:settings",
                "mgmt:audit",
            }
        )
    )
    async def cb_pending_phase_module(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await callback.answer("该模块将在后续阶段接入。", show_alert=False)

    return router
