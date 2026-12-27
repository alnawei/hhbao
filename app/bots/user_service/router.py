"""User Service Bot router providing read-only personal center menu (BOT_FLOW.md §3)."""

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from app.bots.user_service.keyboards import build_user_service_main_menu


def create_user_service_router() -> Router:
    """Create isolated router instance for the singleton User Service Bot."""
    router = Router(name="user_service_bot")

    @router.message(Command("start", "menu"))
    async def cmd_start(message: Message) -> None:
        if message.chat.type != "private":
            return
        await message.answer("👤 个人中心", reply_markup=build_user_service_main_menu())

    @router.callback_query(
        F.data.in_(
            {"user:points", "user:transactions", "user:packets", "user:rounds", "user:profile"}
        )
    )
    async def cb_read_only_placeholder(callback: CallbackQuery) -> None:
        await callback.answer("个人查询详情将在 Phase 3 接入。", show_alert=False)

    return router
