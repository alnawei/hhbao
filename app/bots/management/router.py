"""Management Bot router handling admin-only platform management flows (BOT_FLOW.md §2)."""

from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bots.management.keyboards import (
    build_bot_management_menu,
    build_confirm_add_bot_keyboard,
    build_group_management_menu,
    build_management_main_menu,
)
from app.core.exceptions import AppError
from app.models.enums import BotType
from app.services.bot_service import BotService
from app.services.group_service import GroupService


class AddInteractionBotStates(StatesGroup):
    waiting_token = State()
    confirming = State()


def create_management_router() -> Router:
    """Create isolated router instance for the singleton Management Bot."""
    router = Router(name="management_bot")

    async def _require_admin_user_id(
        telegram_user_id: int | None,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> int | None:
        if telegram_user_id is None:
            return None
        async with session_factory() as session:
            service = BotService(session)
            return await service.resolve_active_admin_user_id(telegram_user_id)

    @router.message(Command("start", "menu"))
    async def cmd_start(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
    ) -> None:
        if message.chat.type != "private":
            return
        admin_user_id = await _require_admin_user_id(
            message.from_user.id if message.from_user else None,
            session_factory,
        )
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
        admin_user_id = await _require_admin_user_id(
            callback.from_user.id if callback.from_user else None,
            session_factory,
        )
        if admin_user_id is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await state.clear()
        if callback.message is not None:
            await callback.message.answer("🏠 管理后台", reply_markup=build_management_main_menu())
        await callback.answer()

    @router.callback_query(F.data == "mgmt:bots")
    async def cb_bots_menu(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user.id, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        if callback.message is not None:
            await callback.message.answer("🤖 Bot 管理", reply_markup=build_bot_management_menu())
        await callback.answer()

    @router.callback_query(F.data.in_({"mgmt:bots:list", "mgmt:bots:user_service", "mgmt:bots:interaction"}))
    async def cb_bots_list(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_manager: Any = None,
        token_cipher: Any = None,
    ) -> None:
        if await _require_admin_user_id(callback.from_user.id, session_factory) is None:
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
        if await _require_admin_user_id(callback.from_user.id, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        async with session_factory() as session:
            service = BotService(session, bot_manager=bot_manager)
            bots = await service.list_bots()
        lines = ["🔍 Bot 运行状态"]
        for b in bots:
            lines.append(f"#{b.id} @{b.bot_username} [{b.bot_type.value}] → {b.runtime_status.value}")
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
        if await _require_admin_user_id(callback.from_user.id, session_factory) is None:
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
        if await _require_admin_user_id(
            message.from_user.id if message.from_user else None, session_factory
        ) is None:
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
        admin_user_id = await _require_admin_user_id(callback.from_user.id, session_factory)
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
            await callback.message.answer("已取消添加 Bot。", reply_markup=build_bot_management_menu())
        await callback.answer()

    @router.callback_query(F.data == "mgmt:groups")
    async def cb_groups_menu(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        if await _require_admin_user_id(callback.from_user.id, session_factory) is None:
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
        if await _require_admin_user_id(callback.from_user.id, session_factory) is None:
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
                bot_label = f"@{g.interaction_bot_username}" if g.interaction_bot_username else "未绑定"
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
        if await _require_admin_user_id(callback.from_user.id, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        if callback.message is not None:
            await callback.message.answer(
                "群组与群互动 Bot 严格遵循 1:1 有效绑定。可通过管理接口 POST /api/v1/groups/{group_id}/bind-bot 完成绑定。",
                reply_markup=build_group_management_menu(),
            )
        await callback.answer()

    @router.callback_query(
        F.data.in_(
            {
                "mgmt:users",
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
        if await _require_admin_user_id(callback.from_user.id, session_factory) is None:
            await callback.answer("无权限访问管理后台。", show_alert=True)
            return
        await callback.answer("该模块将在后续阶段接入。", show_alert=False)

    return router
