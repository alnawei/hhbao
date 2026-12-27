"""User Service Bot router providing read-only personal center flows (BOT_FLOW.md §3)."""

from math import ceil
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from aiogram.types import User as TgUser
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bots.user_service.keyboards import (
    build_back_home_keyboard,
    build_packets_list_keyboard,
    build_packets_menu_keyboard,
    build_points_keyboard,
    build_rounds_keyboard,
    build_transactions_keyboard,
    build_user_service_main_menu,
)
from app.core.exceptions import AppError
from app.models.enums import ActivityType
from app.schemas.point import TransactionCategory
from app.services.point_service import PointService
from app.services.round_service import RoundService
from app.services.user_service import UserService
from app.utils.decimal_utils import format_points

PAGE_SIZE = 5

CATEGORY_LABELS: dict[TransactionCategory, str] = {
    TransactionCategory.ALL: "全部",
    TransactionCategory.INCOME: "收入",
    TransactionCategory.EXPENSE: "支出",
    TransactionCategory.FREEZE: "冻结",
    TransactionCategory.RELEASE: "解冻",
    TransactionCategory.REFUND: "退款",
}


def create_user_service_router() -> Router:
    """Create isolated router instance for the singleton User Service Bot."""
    router = Router(name="user_service_bot")

    async def _identify(
        tg_user: TgUser | None,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None,
        action_name: str,
    ) -> int | None:
        if tg_user is None:
            return None
        async with session_factory() as session:
            user_service = UserService(session)
            user, _, _ = await user_service.identify_or_create_user(
                telegram_user_id=tg_user.id,
                username=tg_user.username,
                first_name=tg_user.first_name,
                last_name=tg_user.last_name,
                bot_id=bot_id,
                activity_type=ActivityType.SERVICE_ACTIVE,
                action_name=action_name,
            )
            return user.id

    @router.message(Command("start", "menu"))
    async def cmd_start(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        if message.chat.type != "private":
            return
        await _identify(message.from_user, session_factory, bot_id, "user_service_start")
        await message.answer("👤 个人中心", reply_markup=build_user_service_main_menu())

    @router.callback_query(F.data == "user:home")
    async def cb_home(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        await _identify(callback.from_user, session_factory, bot_id, "user_service_home")
        if callback.message is not None:
            await callback.message.answer(
                "👤 个人中心", reply_markup=build_user_service_main_menu()
            )
        await callback.answer()

    @router.callback_query(F.data == "user:points")
    async def cb_points(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        user_id = await _identify(callback.from_user, session_factory, bot_id, "view_points")
        if user_id is None:
            await callback.answer("无法识别用户信息。", show_alert=True)
            return
        async with session_factory() as session:
            summary = await PointService(session).get_account_summary(user_id)
        text = (
            "💰 我的积分\n\n"
            f"可用积分：{format_points(summary.available_balance)}\n"
            f"冻结积分：{format_points(summary.frozen_balance)}\n"
            f"账户总积分：{format_points(summary.total_balance)}"
        )
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_points_keyboard())
        await callback.answer()

    @router.callback_query(F.data == "user:transactions")
    async def cb_transactions_entry(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        await _render_transactions(
            callback,
            session_factory=session_factory,
            bot_id=bot_id,
            category=TransactionCategory.ALL,
            page=1,
        )

    @router.callback_query(F.data.startswith("user:tx:"))
    async def cb_transactions_page(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        parts = (callback.data or "").split(":")
        if len(parts) != 4:
            await callback.answer("无效的分页参数。", show_alert=True)
            return
        try:
            category = TransactionCategory(parts[2])
            page = max(int(parts[3]), 1)
        except ValueError:
            await callback.answer("无效的筛选参数。", show_alert=True)
            return
        await _render_transactions(
            callback,
            session_factory=session_factory,
            bot_id=bot_id,
            category=category,
            page=page,
        )

    async def _render_transactions(
        callback: CallbackQuery,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None,
        category: TransactionCategory,
        page: int,
    ) -> None:
        user_id = await _identify(
            callback.from_user,
            session_factory,
            bot_id,
            f"view_transactions_{category.value}",
        )
        if user_id is None:
            await callback.answer("无法识别用户信息。", show_alert=True)
            return
        async with session_factory() as session:
            result = await PointService(session).list_transactions(
                user_id,
                category=category,
                page=page,
                page_size=PAGE_SIZE,
            )
        total_pages = max(ceil(result.total / PAGE_SIZE), 1)
        lines = [
            f"📒 积分记录（{CATEGORY_LABELS[category]}｜第 {page}/{total_pages} 页，共 {result.total} 条）"
        ]
        if not result.items:
            lines.append("暂无记录。")
        else:
            for item in result.items:
                sign = "+" if item.amount > 0 else ""
                reason_label = f" | {item.reason}" if item.reason else ""
                lines.append(
                    f"• [{item.transaction_type.value}] {sign}{format_points(item.amount)} "
                    f"可用：{format_points(item.available_after)} "
                    f"冻结：{format_points(item.frozen_after)}{reason_label}\n"
                    f"  单号：{item.transaction_no} | {item.created_at.strftime('%Y-%m-%d %H:%M')}"
                )
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_transactions_keyboard(
                    category=category,
                    page=page,
                    total_pages=total_pages,
                ),
            )
        await callback.answer()

    @router.callback_query(F.data == "user:packets")
    async def cb_packets_menu(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        await _identify(callback.from_user, session_factory, bot_id, "view_packets_menu")
        if callback.message is not None:
            await callback.message.answer(
                "🧧 红包记录", reply_markup=build_packets_menu_keyboard()
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("user:packets:"))
    async def cb_packets_list(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        parts = (callback.data or "").split(":")
        if len(parts) != 4 or parts[2] not in {"SENT", "CLAIMED"}:
            await callback.answer("无效的红包记录参数。", show_alert=True)
            return
        direction = parts[2]
        try:
            page = max(int(parts[3]), 1)
        except ValueError:
            await callback.answer("无效的页码。", show_alert=True)
            return

        user_id = await _identify(
            callback.from_user,
            session_factory,
            bot_id,
            f"view_packets_{direction}",
        )
        if user_id is None:
            await callback.answer("无法识别用户信息。", show_alert=True)
            return
        async with session_factory() as session:
            result = await UserService(session).list_user_packets(
                user_id,
                direction=direction,
                page=page,
                page_size=PAGE_SIZE,
            )

        if direction == "SENT":
            total_pages = max(ceil(result.sent_total / PAGE_SIZE), 1)
            lines = [f"📤 我发出的红包（第 {page}/{total_pages} 页，共 {result.sent_total} 条）"]
            if not result.sent_items:
                lines.append("暂无记录。")
            else:
                for p in result.sent_items:
                    lines.append(
                        f"• 编号：{p.packet_no}\n"
                        f"  群组：{p.group_name} | 总积分：{format_points(p.total_points)} "
                        f"| 已领：{format_points(p.claimed_points)} "
                        f"| 剩余：{format_points(p.remaining_points)} | 状态：{p.status.value}"
                    )
        else:
            total_pages = max(ceil(result.claimed_total / PAGE_SIZE), 1)
            lines = [
                f"📥 我领取的红包（第 {page}/{total_pages} 页，共 {result.claimed_total} 条）"
            ]
            if not result.claimed_items:
                lines.append("暂无记录。")
            else:
                for c in result.claimed_items:
                    lines.append(
                        f"• 编号：{c.packet_no}\n"
                        f"  群组：{c.group_name} | 领取积分：{format_points(c.claim_points)} "
                        f"| 状态：{c.claim_status.value} | {c.claimed_at.strftime('%Y-%m-%d %H:%M')}"
                    )

        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_packets_list_keyboard(
                    direction=direction,
                    page=page,
                    total_pages=total_pages,
                ),
            )
        await callback.answer()

    @router.callback_query(F.data == "user:rounds")
    async def cb_rounds_entry(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        await _render_rounds(callback, session_factory=session_factory, bot_id=bot_id, page=1)

    @router.callback_query(F.data.startswith("user:rounds:"))
    async def cb_rounds_page(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        parts = (callback.data or "").split(":")
        if len(parts) != 3:
            await callback.answer("无效的页码参数。", show_alert=True)
            return
        try:
            page = max(int(parts[2]), 1)
        except ValueError:
            await callback.answer("无效的页码。", show_alert=True)
            return
        await _render_rounds(callback, session_factory=session_factory, bot_id=bot_id, page=page)

    async def _render_rounds(
        callback: CallbackQuery,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None,
        page: int,
    ) -> None:
        user_id = await _identify(callback.from_user, session_factory, bot_id, "view_rounds")
        if user_id is None:
            await callback.answer("无法识别用户信息。", show_alert=True)
            return
        async with session_factory() as session:
            result = await UserService(session).list_user_rounds(
                user_id,
                page=page,
                page_size=PAGE_SIZE,
            )
        total_pages = max(ceil(result.total / PAGE_SIZE), 1)
        lines = [f"🎁 礼包记录（第 {page}/{total_pages} 页，共 {result.total} 条）"]
        if not result.items:
            lines.append("暂无记录。")
        else:
            for r in result.items:
                best_text = r.best_user_display if r.best_user_display else "暂未产生"
                chain_text = "是" if r.is_chain_success else "否"
                next_id_text = str(r.next_round_id) if r.next_round_id is not None else "无"
                lines.append(
                    f"• 参与轮次：{r.round_no}（{r.group_name}）\n"
                    f"  领取积分：{format_points(r.claim_points)}\n"
                    f"  轮次状态（round_status）：{r.round_status.value}\n"
                    f"  下一轮申请状态（next_round_status）：{r.next_round_status.value}\n"
                    f"  最佳领取者结果：{best_text}\n"
                    f"  是否成功接龙：{chain_text} | 下一轮创建记录：{next_id_text}"
                )
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_rounds_keyboard(page=page, total_pages=total_pages),
            )
        await callback.answer()

    @router.callback_query(F.data == "user:profile")
    async def cb_profile(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
    ) -> None:
        user_id = await _identify(callback.from_user, session_factory, bot_id, "view_profile")
        if user_id is None:
            await callback.answer("无法识别用户信息。", show_alert=True)
            return
        async with session_factory() as session:
            detail = await UserService(session).get_user_detail(user_id)
        username_label = f"@{detail.username}" if detail.username else "未设置"
        invitation_text = (
            f"{detail.invitation.group_name}（邀请码：{detail.invitation.invite_code}）"
            if detail.invitation is not None
            else "无"
        )
        text = (
            "👤 个人资料\n\n"
            f"Telegram ID：{detail.telegram_user_id}\n"
            f"Username：{username_label}\n"
            f"First Name：{detail.first_name or '未设置'}\n"
            f"Last Name：{detail.last_name or '未设置'}\n"
            f"账户状态：{detail.status.value}\n"
            f"注册时间：{detail.created_at.strftime('%Y-%m-%d %H:%M UTC')}\n"
            f"最近活跃：{detail.last_active_at.strftime('%Y-%m-%d %H:%M UTC')}\n"
            f"邀请归属：{invitation_text}"
        )
        if callback.message is not None:
            await callback.message.answer(text, reply_markup=build_back_home_keyboard())
        await callback.answer()

    @router.callback_query(F.data.startswith("rnd:next:confirm:"))
    async def cb_next_round_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bot_manager: Any = None,
    ) -> None:
        try:
            round_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的轮次参数。", show_alert=True)
            return
        user_id = await _identify(
            callback.from_user, session_factory, bot_id, "confirm_next_round"
        )
        if user_id is None:
            await callback.answer("无法识别用户信息。", show_alert=True)
            return
        async with session_factory() as session:
            try:
                res = await RoundService(
                    session,
                    publisher=bot_manager,
                    offer_notifier=bot_manager,
                ).confirm_next_round(
                    round_id=round_id,
                    actor_user_id=user_id,
                    idempotency_key=f"usr_next_confirm:{bot_id}:{round_id}:{callback.id}",
                    auto_publish=True,
                    source_info={"channel": "user_service_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 已确认创建下一轮礼包：{res.next_round.round_no}\n"
                f"红包编号：{res.packet.packet_no}\n"
                f"固定金额：{format_points(res.next_round.total_amount)}（扣除自个人可用积分）\n"
                f"上一轮状态：{res.parent_round.round_status.value} / {res.parent_round.next_round_status.value}",
                reply_markup=build_back_home_keyboard(),
            )
        await callback.answer("已确认创建下一轮礼包。")

    @router.callback_query(F.data.startswith("rnd:next:decline:"))
    async def cb_next_round_decline(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bot_manager: Any = None,
    ) -> None:
        try:
            round_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的轮次参数。", show_alert=True)
            return
        user_id = await _identify(
            callback.from_user, session_factory, bot_id, "decline_next_round"
        )
        if user_id is None:
            await callback.answer("无法识别用户信息。", show_alert=True)
            return
        async with session_factory() as session:
            try:
                res = await RoundService(
                    session,
                    publisher=bot_manager,
                    offer_notifier=bot_manager,
                ).decline_next_round(
                    round_id=round_id,
                    actor_user_id=user_id,
                    is_timeout=False,
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        if callback.message is not None:
            await callback.message.answer(
                f"已记录暂不参与下一轮。\n"
                f"轮次状态：{res.round_status.value} | 下一轮状态：{res.next_round_status.value}",
                reply_markup=build_back_home_keyboard(),
            )
        await callback.answer("已暂不参与下一轮。")

    return router
