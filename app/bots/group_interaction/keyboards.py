"""Inline keyboards for Group Interaction Bots aligned with BOT_FLOW.md §4."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def build_group_main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="发送积分红包", callback_data="grp:packet:create"),
                InlineKeyboardButton(text="查看当前红包", callback_data="grp:packet:current"),
            ],
            [
                InlineKeyboardButton(text="活动记录", callback_data="grp:records"),
                InlineKeyboardButton(text="群组规则", callback_data="grp:rules"),
            ],
        ]
    )
