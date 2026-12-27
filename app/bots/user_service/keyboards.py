"""Read-only inline keyboards for the User Service Bot (BOT_FLOW.md §3)."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.schemas.point import TransactionCategory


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


def build_points_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📒 积分明细", callback_data="user:tx:ALL:1")],
            [InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="user:home")],
        ]
    )


def build_transactions_keyboard(
    *,
    category: TransactionCategory,
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="全部", callback_data="user:tx:ALL:1"),
            InlineKeyboardButton(text="收入", callback_data="user:tx:INCOME:1"),
            InlineKeyboardButton(text="支出", callback_data="user:tx:EXPENSE:1"),
        ],
        [
            InlineKeyboardButton(text="冻结", callback_data="user:tx:FREEZE:1"),
            InlineKeyboardButton(text="解冻", callback_data="user:tx:RELEASE:1"),
            InlineKeyboardButton(text="退款", callback_data="user:tx:REFUND:1"),
        ],
    ]
    nav: list[InlineKeyboardButton] = []
    if page > 1:
        nav.append(
            InlineKeyboardButton(
                text="⬅️ 上一页", callback_data=f"user:tx:{category.value}:{page - 1}"
            )
        )
    if page < total_pages:
        nav.append(
            InlineKeyboardButton(
                text="下一页 ➡️", callback_data=f"user:tx:{category.value}:{page + 1}"
            )
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="user:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_packets_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📤 我发出的", callback_data="user:packets:SENT:1"),
                InlineKeyboardButton(text="📥 我领取的", callback_data="user:packets:CLAIMED:1"),
            ],
            [InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="user:home")],
        ]
    )


def build_packets_list_keyboard(
    *,
    direction: str,
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="📤 我发出的", callback_data="user:packets:SENT:1"),
            InlineKeyboardButton(text="📥 我领取的", callback_data="user:packets:CLAIMED:1"),
        ]
    ]
    nav: list[InlineKeyboardButton] = []
    if page > 1:
        nav.append(
            InlineKeyboardButton(
                text="⬅️ 上一页", callback_data=f"user:packets:{direction}:{page - 1}"
            )
        )
    if page < total_pages:
        nav.append(
            InlineKeyboardButton(
                text="下一页 ➡️", callback_data=f"user:packets:{direction}:{page + 1}"
            )
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="user:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_rounds_keyboard(*, page: int, total_pages: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    nav: list[InlineKeyboardButton] = []
    if page > 1:
        nav.append(InlineKeyboardButton(text="⬅️ 上一页", callback_data=f"user:rounds:{page - 1}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton(text="下一页 ➡️", callback_data=f"user:rounds:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="user:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_back_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="user:home")]]
    )
