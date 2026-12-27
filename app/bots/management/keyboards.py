"""Inline keyboards for the Management Bot aligned with BOT_FLOW.md §2."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.schemas.admin import AuditLogItem, ScheduledTaskItem
from app.schemas.bot import BotResponse
from app.schemas.group import GroupResponse
from app.schemas.packet import PacketDetailResponse
from app.schemas.round import RoundDetailResponse
from app.schemas.staff import StaffDetailResponse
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


def build_group_list_keyboard(groups: list[GroupResponse]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for g in groups:
        bot_label = f"@{g.interaction_bot_username}" if g.interaction_bot_username else "未绑定"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"#{g.id} {g.group_name} ({bot_label})",
                    callback_data=f"mgmt:group:detail:{g.id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="⬅️ 返回群组管理", callback_data="mgmt:groups")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_group_detail_keyboard(group_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="群组参数与开关", callback_data=f"mgmt:group:cfg:{group_id}"
                ),
                InlineKeyboardButton(
                    text="群组权限", callback_data=f"mgmt:group:perms:{group_id}"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📊 群组统计", callback_data=f"mgmt:group:stats:{group_id}"
                )
            ],
            [InlineKeyboardButton(text="⬅️ 返回群组列表", callback_data="mgmt:groups:list")],
        ]
    )


def build_group_config_keyboard(
    *,
    group_id: int,
    enable_normal: bool,
    enable_welfare: bool,
    enable_gift_round: bool = False,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="修改最低积分", callback_data=f"mgmt:group:edit:{group_id}:min_amount"
                ),
                InlineKeyboardButton(
                    text="修改最高积分", callback_data=f"mgmt:group:edit:{group_id}:max_amount"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="修改默认份数", callback_data=f"mgmt:group:edit:{group_id}:default_count"
                ),
                InlineKeyboardButton(
                    text="修改有效期", callback_data=f"mgmt:group:edit:{group_id}:default_expire"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="修改参与门槛", callback_data=f"mgmt:group:edit:{group_id}:threshold"
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"普通红包开关：{'开启' if enable_normal else '关闭'}（点击切换）",
                    callback_data=f"mgmt:group:toggle:{group_id}:normal",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"福利红包开关：{'开启' if enable_welfare else '关闭'}（点击切换）",
                    callback_data=f"mgmt:group:toggle:{group_id}:welfare",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"礼包接龙开关：{'开启' if enable_gift_round else '关闭'}（点击切换）",
                    callback_data=f"mgmt:group:toggle:{group_id}:gift_round",
                )
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ 返回群组详情", callback_data=f"mgmt:group:detail:{group_id}"
                )
            ],
        ]
    )


def build_group_permissions_keyboard(group_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="允许 USER 发普通红包",
                    callback_data=f"mgmt:group:perm:{group_id}:USER:PACKET_CREATE:ALLOW",
                ),
                InlineKeyboardButton(
                    text="拒绝 USER 发普通红包",
                    callback_data=f"mgmt:group:perm:{group_id}:USER:PACKET_CREATE:DENY",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="允许 ADMIN 发福利红包",
                    callback_data=f"mgmt:group:perm:{group_id}:ADMIN:WELFARE_PACKET_CREATE:ALLOW",
                ),
                InlineKeyboardButton(
                    text="拒绝 ADMIN 发福利红包",
                    callback_data=f"mgmt:group:perm:{group_id}:ADMIN:WELFARE_PACKET_CREATE:DENY",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ 返回群组详情", callback_data=f"mgmt:group:detail:{group_id}"
                )
            ],
        ]
    )


def build_packet_management_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📋 红包列表", callback_data="mgmt:packets:list:1")],
            [InlineKeyboardButton(text="🎁 礼包轮次", callback_data="mgmt:rounds:list:1")],
            [InlineKeyboardButton(text="⚠️ 异常记录", callback_data="mgmt:packets:anomalies")],
            [InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="mgmt:home")],
        ]
    )


def build_packet_list_keyboard(
    *,
    packets: list[PacketDetailResponse],
    callback_prefix: str,
    page: int,
    total_pages: int,
    back_data: str = "mgmt:packets",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for p in packets:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"#{p.id} {p.packet_no[-6:]} {p.status.value}",
                    callback_data=f"mgmt:packet:detail:{p.id}",
                )
            ]
        )
    nav: list[InlineKeyboardButton] = []
    if page > 1:
        nav.append(
            InlineKeyboardButton(text="⬅️ 上一页", callback_data=f"{callback_prefix}:{page - 1}")
        )
    if page < total_pages:
        nav.append(
            InlineKeyboardButton(text="下一页 ➡️", callback_data=f"{callback_prefix}:{page + 1}")
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="⬅️ 返回", callback_data=back_data)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_packet_detail_keyboard(
    packet_id: int,
    *,
    is_scheduled: bool,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text="📊 领取记录", callback_data=f"mgmt:packet:claims:{packet_id}:1"
            )
        ]
    ]
    if is_scheduled:
        rows.append(
            [
                InlineKeyboardButton(
                    text="❌ 取消定时发布", callback_data=f"mgmt:packet:cancel:{packet_id}"
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="⬅️ 返回红包列表", callback_data="mgmt:packets:list:1")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_packet_claims_pagination_keyboard(
    *,
    packet_id: int,
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    nav: list[InlineKeyboardButton] = []
    if page > 1:
        nav.append(
            InlineKeyboardButton(
                text="⬅️ 上一页", callback_data=f"mgmt:packet:claims:{packet_id}:{page - 1}"
            )
        )
    if page < total_pages:
        nav.append(
            InlineKeyboardButton(
                text="下一页 ➡️", callback_data=f"mgmt:packet:claims:{packet_id}:{page + 1}"
            )
        )
    if nav:
        rows.append(nav)
    rows.append(
        [
            InlineKeyboardButton(
                text="⬅️ 返回红包详情", callback_data=f"mgmt:packet:detail:{packet_id}"
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_welfare_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎁 创建福利红包", callback_data="mgmt:welfare:create"),
                InlineKeyboardButton(text="⏰ 定时发布", callback_data="mgmt:welfare:schedule"),
            ],
            [
                InlineKeyboardButton(text="📋 活动列表", callback_data="mgmt:welfare:list:1"),
                InlineKeyboardButton(text="📊 活动统计", callback_data="mgmt:welfare:stats"),
            ],
            [InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="mgmt:home")],
        ]
    )


def build_welfare_group_select_keyboard(groups: list[GroupResponse]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=f"#{g.id} {g.group_name}",
                callback_data=f"mgmt:welfare:grp:{g.id}",
            )
        ]
        for g in groups
    ]
    rows.append([InlineKeyboardButton(text="⬅️ 返回福利活动", callback_data="mgmt:welfare")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_confirm_welfare_keyboard(confirm_token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ 确认创建", callback_data=f"mgmt:welfare:confirm:{confirm_token}"
                ),
                InlineKeyboardButton(text="❌ 取消", callback_data="mgmt:welfare:cancel"),
            ]
        ]
    )


def build_round_list_keyboard(
    *,
    rounds: list[RoundDetailResponse],
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for r in rounds:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"#{r.id} {r.round_no[-6:]} {r.round_status.value}/{r.next_round_status.value}",
                    callback_data=f"mgmt:round:detail:{r.id}",
                )
            ]
        )
    nav: list[InlineKeyboardButton] = []
    if page > 1:
        nav.append(
            InlineKeyboardButton(text="⬅️ 上一页", callback_data=f"mgmt:rounds:list:{page - 1}")
        )
    if page < total_pages:
        nav.append(
            InlineKeyboardButton(text="下一页 ➡️", callback_data=f"mgmt:rounds:list:{page + 1}")
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="⬅️ 返回红包管理", callback_data="mgmt:packets")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_round_detail_keyboard(
    round_id: int,
    *,
    is_active: bool,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if is_active:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔒 提前锁定", callback_data=f"mgmt:round:lock:{round_id}"
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="⬅️ 返回轮次列表", callback_data="mgmt:rounds:list:1")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# -------------------- Phase 6: Restricted Staff Menu -------------------- #
def build_staff_restricted_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💰 我的礼包资金", callback_data="staff:fund"),
                InlineKeyboardButton(text="🔗 我的邀请链接", callback_data="staff:invites"),
            ],
            [
                InlineKeyboardButton(text="📊 我的群组统计", callback_data="staff:stats"),
                InlineKeyboardButton(text="📝 我的奖励审核", callback_data="staff:reviews"),
            ],
        ]
    )


def build_staff_back_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ 返回工作人员菜单", callback_data="staff:home")]
        ]
    )


# -------------------- Phase 6: Admin Staff Management -------------------- #
def build_staff_management_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📋 工作人员列表", callback_data="mgmt:staff:list:1"),
                InlineKeyboardButton(text="➕ 添加工作人员", callback_data="mgmt:staff:add"),
            ],
            [
                InlineKeyboardButton(text="👨‍💼 负责人分配", callback_data="mgmt:staff:assign:primary"),
                InlineKeyboardButton(text="🤝 协助人员", callback_data="mgmt:staff:assign:assistant"),
            ],
            [
                InlineKeyboardButton(text="🔗 邀请链接", callback_data="mgmt:staff:invites:1"),
                InlineKeyboardButton(text="📊 工作人员统计", callback_data="mgmt:staff:stats:1"),
            ],
            [InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="mgmt:home")],
        ]
    )


def build_staff_list_keyboard(
    *,
    staff_items: list[StaffDetailResponse],
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for st in staff_items:
        label = st.first_name or (f"@{st.username}" if st.username else f"TG {st.telegram_user_id}")
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"#{st.id} {label} [{st.staff_status.value}]",
                    callback_data=f"mgmt:staff:detail:{st.id}",
                )
            ]
        )
    nav: list[InlineKeyboardButton] = []
    if page > 1:
        nav.append(
            InlineKeyboardButton(text="⬅️ 上一页", callback_data=f"mgmt:staff:list:{page - 1}")
        )
    if page < total_pages:
        nav.append(
            InlineKeyboardButton(text="下一页 ➡️", callback_data=f"mgmt:staff:list:{page + 1}")
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="⬅️ 返回工作人员管理", callback_data="mgmt:staff")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_staff_detail_keyboard(
    staff_id: int,
    *,
    is_active: bool,
) -> InlineKeyboardMarkup:
    toggle_text = "🚫 停用工作人员" if is_active else "✅ 启用工作人员"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="划拨礼包资金", callback_data=f"mgmt:staff:alloc:{staff_id}"),
                InlineKeyboardButton(text="回收礼包资金", callback_data=f"mgmt:staff:reclaim:{staff_id}"),
            ],
            [
                InlineKeyboardButton(text="查看邀请链接", callback_data=f"mgmt:staff:links_one:{staff_id}"),
                InlineKeyboardButton(text="查看绩效统计", callback_data=f"mgmt:staff:stats_one:{staff_id}"),
            ],
            [InlineKeyboardButton(text=toggle_text, callback_data=f"mgmt:staff:toggle:{staff_id}")],
            [InlineKeyboardButton(text="⬅️ 返回工作人员列表", callback_data="mgmt:staff:list:1")],
        ]
    )


def build_staff_bot_select_keyboard(
    bots: list[BotResponse],
    *,
    role: str,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=f"#{b.id} @{b.bot_username}",
                callback_data=f"mgmt:staff:assign_bot:{role}:{b.id}",
            )
        ]
        for b in bots
    ]
    rows.append([InlineKeyboardButton(text="⬅️ 返回工作人员管理", callback_data="mgmt:staff")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_staff_pick_for_bot_keyboard(
    staff_items: list[StaffDetailResponse],
    *,
    role: str,
    bot_id: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for st in staff_items:
        label = st.first_name or f"TG {st.telegram_user_id}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"#{st.id} {label}",
                    callback_data=f"mgmt:staff:assign_pick:{role}:{bot_id}:{st.id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="⬅️ 返回工作人员管理", callback_data="mgmt:staff")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_confirm_staff_op_keyboard(confirm_data: str, *, staff_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ 确认执行", callback_data=confirm_data),
                InlineKeyboardButton(text="❌ 取消", callback_data=f"mgmt:staff:detail:{staff_id}"),
            ]
        ]
    )


# -------------------- Phase 7: Stats, Settings, Tasks, Audit & Alerts -------------------- #
def build_stats_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📈 全平台总览", callback_data="mgmt:stats:overview"),
                InlineKeyboardButton(text="🏘 群组统计", callback_data="mgmt:stats:groups"),
            ],
            [
                InlineKeyboardButton(text="🎁 福利活动统计", callback_data="mgmt:stats:welfare"),
                InlineKeyboardButton(text="✅ 账本一致性对账", callback_data="mgmt:stats:reconcile"),
            ],
            [InlineKeyboardButton(text="⚠️ 异常告警", callback_data="mgmt:stats:alerts")],
            [InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="mgmt:home")],
        ]
    )


def build_stats_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ 返回数据统计", callback_data="mgmt:stats")]
        ]
    )


def build_settings_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🤝 修改协助人员上限", callback_data="mgmt:settings:edit_max_assistants"
                )
            ],
            [
                InlineKeyboardButton(text="⏰ 定时任务列表", callback_data="mgmt:settings:tasks:1"),
                InlineKeyboardButton(text="🔄 执行任务与轮次恢复", callback_data="mgmt:settings:recover"),
            ],
            [InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="mgmt:home")],
        ]
    )


def build_tasks_list_keyboard(
    *,
    tasks: list[ScheduledTaskItem],
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for task in tasks:
        if task.task_status == "FAILED":
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🔁 重试任务 #{task.id} ({task.task_type})",
                        callback_data=f"mgmt:settings:task_retry:{task.id}",
                    )
                ]
            )
    nav: list[InlineKeyboardButton] = []
    if page > 1:
        nav.append(
            InlineKeyboardButton(text="⬅️ 上一页", callback_data=f"mgmt:settings:tasks:{page - 1}")
        )
    if page < total_pages:
        nav.append(
            InlineKeyboardButton(text="下一页 ➡️", callback_data=f"mgmt:settings:tasks:{page + 1}")
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="⬅️ 返回系统设置", callback_data="mgmt:settings")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_audit_list_keyboard(
    *,
    logs: list[AuditLogItem],
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for log in logs:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"#{log.id} {log.action_type} ({log.target_type}:{log.target_id})",
                    callback_data=f"mgmt:audit:detail:{log.id}",
                )
            ]
        )
    nav: list[InlineKeyboardButton] = []
    if page > 1:
        nav.append(
            InlineKeyboardButton(text="⬅️ 上一页", callback_data=f"mgmt:audit:list:{page - 1}")
        )
    if page < total_pages:
        nav.append(
            InlineKeyboardButton(text="下一页 ➡️", callback_data=f"mgmt:audit:list:{page + 1}")
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="⬅️ 返回主菜单", callback_data="mgmt:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_audit_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ 返回操作日志", callback_data="mgmt:audit:list:1")]
        ]
    )


def build_confirm_group_param_keyboard(confirm_token: str, *, group_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ 确认修改", callback_data=f"mgmt:group:edit_confirm:{confirm_token}"
                ),
                InlineKeyboardButton(text="❌ 取消", callback_data=f"mgmt:group:cfg:{group_id}"),
            ]
        ]
    )


def build_scheduled_welfare_group_select_keyboard(groups: list[GroupResponse]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=f"#{g.id} {g.group_name}",
                callback_data=f"mgmt:welfare:sch_grp:{g.id}",
            )
        ]
        for g in groups
    ]
    rows.append([InlineKeyboardButton(text="⬅️ 返回福利活动", callback_data="mgmt:welfare")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_confirm_scheduled_welfare_keyboard(confirm_token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ 确认定时创建", callback_data=f"mgmt:welfare:sch_confirm:{confirm_token}"
                ),
                InlineKeyboardButton(text="❌ 取消", callback_data="mgmt:welfare:cancel"),
            ]
        ]
    )


