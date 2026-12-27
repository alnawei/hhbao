"""Inline keyboards for the Management Bot aligned with BOT_FLOW.md §2."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def build_management_main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="👥 用户管理", callback_data="mgmt:users"),
                InlineKeyboardButton(text="🤖 Bot 管理", callback_data="mgmt:bots"),
            ],
            [
                InlineKeyboardButton(text="🏘 群组管理", callback_data="mgmt:groups"),
                InlineKeyboardButton(text="👨‍💼 工作人员管理", callback_data="mgmt:staff"),
            ],
            [
                InlineKeyboardButton(text="🧧 红包管理", callback_data="mgmt:packets"),
                InlineKeyboardButton(text="🎁 福利活动", callback_data="mgmt:welfare"),
            ],
            [
                InlineKeyboardButton(text="📊 数据统计", callback_data="mgmt:stats"),
                InlineKeyboardButton(text="⚙️ 系统设置", callback_data="mgmt:settings"),
            ],
            [
                InlineKeyboardButton(text="📝 操作日志", callback_data="mgmt:audit"),
            ],
        ]
    )


def build_bot_management_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="👤 用户服务 Bot", callback_data="mgmt:bots:user_service")],
            [InlineKeyboardButton(text="🤖 群互动 Bot", callback_data="mgmt:bots:interaction")],
            [InlineKeyboardButton(text="➕ 添加群互动 Bot", callback_data="mgmt:bots:add")],
            [InlineKeyboardButton(text="📋 Bot 列表", callback_data="mgmt:bots:list")],
            [InlineKeyboardButton(text="🔍 运行状态", callback_data="mgmt:bots:runtime")],
            [InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="mgmt:home")],
        ]
    )


def build_confirm_add_bot_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ 确认添加", callback_data="mgmt:bots:add_confirm"),
                InlineKeyboardButton(text="❌ 取消", callback_data="mgmt:bots:add_cancel"),
            ]
        ]
    )


def build_group_management_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📋 群组列表", callback_data="mgmt:groups:list")],
            [InlineKeyboardButton(text="🔗 绑定群互动 Bot", callback_data="mgmt:groups:bind_help")],
            [InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="mgmt:home")],
        ]
    )
