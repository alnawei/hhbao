"""Inline keyboards for the Management Bot aligned with BOT_FLOW.md §2."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.schemas.user import UserDetailResponse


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


def build_user_management_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔍 搜索用户", callback_data="mgmt:users:search"),
                InlineKeyboardButton(text="📋 用户列表", callback_data="mgmt:users:list:1"),
            ],
            [
                InlineKeyboardButton(text="💰 积分管理", callback_data="mgmt:users:points_help"),
                InlineKeyboardButton(text="🔒 冻结管理", callback_data="mgmt:users:frozen:1"),
            ],
            [
                InlineKeyboardButton(text="📊 用户统计", callback_data="mgmt:users:stats"),
            ],
            [InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="mgmt:home")],
        ]
    )


def build_user_list_keyboard(
    *,
    users: list[UserDetailResponse],
    callback_prefix: str,
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for u in users:
        label = u.first_name or (f"@{u.username}" if u.username else f"ID {u.telegram_user_id}")
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"#{u.id} {label} ({u.telegram_user_id})",
                    callback_data=f"mgmt:user:detail:{u.id}",
                )
            ]
        )
    nav: list[InlineKeyboardButton] = []
    if page > 1:
        nav.append(
            InlineKeyboardButton(
                text="⬅️ 上一页", callback_data=f"{callback_prefix}:{page - 1}"
            )
        )
    if page < total_pages:
        nav.append(
            InlineKeyboardButton(
                text="下一页 ➡️", callback_data=f"{callback_prefix}:{page + 1}"
            )
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="⬅️ 返回用户管理", callback_data="mgmt:users")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_user_detail_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="发放积分", callback_data=f"mgmt:user:grant:{user_id}"),
                InlineKeyboardButton(text="扣除积分", callback_data=f"mgmt:user:deduct:{user_id}"),
            ],
            [
                InlineKeyboardButton(text="冻结账户", callback_data=f"mgmt:user:freeze:{user_id}"),
                InlineKeyboardButton(text="解除冻结", callback_data=f"mgmt:user:unfreeze:{user_id}"),
            ],
            [
                InlineKeyboardButton(text="查看流水", callback_data=f"mgmt:user:tx:{user_id}:1"),
                InlineKeyboardButton(
                    text="查看红包记录", callback_data=f"mgmt:user:packets:{user_id}:1"
                ),
            ],
            [InlineKeyboardButton(text="⬅️ 返回用户管理", callback_data="mgmt:users")],
        ]
    )


def build_confirm_operation_keyboard(confirm_data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ 确认执行", callback_data=confirm_data),
                InlineKeyboardButton(text="❌ 取消", callback_data="mgmt:user:op_cancel"),
            ]
        ]
    )


def build_user_records_pagination_keyboard(
    *,
    callback_prefix: str,
    user_id: int,
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    nav: list[InlineKeyboardButton] = []
    if page > 1:
        nav.append(
            InlineKeyboardButton(
                text="⬅️ 上一页", callback_data=f"{callback_prefix}:{user_id}:{page - 1}"
            )
        )
    if page < total_pages:
        nav.append(
            InlineKeyboardButton(
                text="下一页 ➡️", callback_data=f"{callback_prefix}:{user_id}:{page + 1}"
            )
        )
    if nav:
        rows.append(nav)
    rows.append(
        [InlineKeyboardButton(text="⬅️ 返回用户详情", callback_data=f"mgmt:user:detail:{user_id}")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)
