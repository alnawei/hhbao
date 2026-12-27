"""Read-only inline keyboards for the User Service Bot (BOT_FLOW.md §3)."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def build_user_service_main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💰 我的积分", callback_data="user:points"),
                InlineKeyboardButton(text="📒 积分记录", callback_data="user:transactions"),
            ],
            [
                InlineKeyboardButton(text="🧧 红包记录", callback_data="user:packets"),
                InlineKeyboardButton(text="🎁 礼包记录", callback_data="user:rounds"),
            ],
            [
                InlineKeyboardButton(text="👤 个人资料", callback_data="user:profile"),
            ],
        ]
    )
