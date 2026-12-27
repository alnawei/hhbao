"""Group Interaction Bot router protected by strict group binding guard (BOT_FLOW.md §4)."""

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from aiogram.types import User as TgUser
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bots.base import GroupBindingGuardMiddleware
from app.bots.group_interaction.keyboards import build_group_main_menu
from app.models.bot import TelegramGroup
from app.services.group_service import GroupService
from app.services.user_service import UserService


def create_group_interaction_router() -> Router:
    """Create isolated router instance for each dynamic Group Interaction Bot."""
    router = Router(name="group_interaction_bot")
    guard = GroupBindingGuardMiddleware()
    router.message.middleware(guard)
    router.callback_query.middleware(guard)

    async def _ensure_identified(
        tg_user: TgUser | None,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None,
        bound_group: TelegramGroup | None,
    ) -> None:
        if tg_user is None:
            return
        async with session_factory() as session:
            await UserService(session).identify_or_create_user(
                telegram_user_id=tg_user.id,
                username=tg_user.username,
                first_name=tg_user.first_name,
                last_name=tg_user.last_name,
                bot_id=bot_id,
                group_id=bound_group.id if bound_group is not None else None,
            )

    @router.message(Command("start", "menu"))
    async def cmd_start(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
    ) -> None:
        if message.chat.type == "private":
            await message.answer("请在已绑定的 Telegram 群组中使用本互动 Bot。")
            return
        await _ensure_identified(message.from_user, session_factory, bot_id, bound_group)
        group_label = bound_group.group_name if bound_group is not None else message.chat.title or ""
        await message.answer(
            f"🧧 积分红包互动\n群组：{group_label}",
            reply_markup=build_group_main_menu(),
        )

    @router.callback_query(F.data == "grp:rules")
    async def cb_rules(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
    ) -> None:
        if bound_group is None:
            await callback.answer("当前群组未授权绑定此 Bot。", show_alert=True)
            return
        await _ensure_identified(callback.from_user, session_factory, bot_id, bound_group)
        async with session_factory() as session:
            config = await GroupService(session).get_group_config(bound_group.id)
        threshold_text = (
            "豁免"
            if config.participation_balance_threshold == 0
            else f"严格大于 {config.participation_balance_threshold}"
        )
        rules_text = (
            f"📜 群组规则（配置版本 v{config.config_version}）\n"
            f"红包积分范围：{config.min_packet_amount} ~ {config.max_packet_amount}\n"
            f"份数范围：{config.min_packet_count} ~ {config.max_packet_count}（默认 {config.default_packet_count}）\n"
            f"默认有效期：{config.default_expire_minutes} 分钟（允许 {config.min_expire_minutes}~{config.max_expire_minutes} 分钟）\n"
            f"参与门槛：{threshold_text}\n"
            f"普通红包：{'开启' if config.enable_normal_packet else '关闭'} | "
            f"福利红包：{'开启' if config.enable_welfare_packet else '关闭'} | "
            f"礼包轮次：{'开启' if config.enable_gift_round else '关闭'}"
        )
        if callback.message is not None:
            await callback.message.answer(rules_text)
        await callback.answer()

    @router.callback_query(
        F.data.in_({"grp:packet:create", "grp:packet:current", "grp:records"})
    )
    async def cb_packet_placeholder(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
    ) -> None:
        await _ensure_identified(callback.from_user, session_factory, bot_id, bound_group)
        await callback.answer("红包功能将在 Phase 4 接入。", show_alert=False)

    return router
