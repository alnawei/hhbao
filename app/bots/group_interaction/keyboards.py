"""Inline keyboards for Group Interaction Bots aligned with BOT_FLOW.md §4."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.schemas.packet import PacketDetailResponse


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


def build_confirm_packet_keyboard(confirm_token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ 确认发送",
                    callback_data=f"grp:pkt:create_confirm:{confirm_token}",
                ),
                InlineKeyboardButton(text="❌ 取消", callback_data="grp:pkt:create_cancel"),
            ]
        ]
    )


def build_active_packets_keyboard(packets: list[PacketDetailResponse]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for pkt in packets:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"立即领取 ({pkt.packet_no[-6:]})",
                    callback_data=f"grp:pkt:claim:{pkt.id}",
                ),
                InlineKeyboardButton(
                    text=f"查看进度 {pkt.claimed_count}/{pkt.total_count}",
                    callback_data=f"grp:pkt:progress:{pkt.id}",
                ),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)
