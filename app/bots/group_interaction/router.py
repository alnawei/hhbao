"""Group Interaction Bot router protected by strict group binding guard (BOT_FLOW.md §4)."""

from decimal import Decimal
import secrets
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.types import User as TgUser
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bots.base import GroupBindingGuardMiddleware
from app.bots.group_interaction.keyboards import (
    build_active_packets_keyboard,
    build_confirm_packet_keyboard,
    build_group_main_menu,
)
from app.core.exceptions import AppError
from app.models.bot import TelegramGroup
from app.models.enums import ClaimStatus, GroupPermissionCode, PacketType, RoundStatus
from app.services.claim_service import ClaimService
from app.services.group_service import GroupService
from app.services.packet_service import PacketService
from app.services.permission_service import PermissionService
from app.services.round_service import RoundService, build_round_progress_keyboard
from app.services.user_service import UserService
from app.utils.decimal_utils import format_points, parse_decimal_amount


class CreatePacketStates(StatesGroup):
    waiting_amount = State()
    waiting_count = State()
    confirming = State()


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
    ) -> int | None:
        if tg_user is None:
            return None
        async with session_factory() as session:
            user, _, _ = await UserService(session).identify_or_create_user(
                telegram_user_id=tg_user.id,
                username=tg_user.username,
                first_name=tg_user.first_name,
                last_name=tg_user.last_name,
                bot_id=bot_id,
                group_id=bound_group.id if bound_group is not None else None,
            )
            return user.id

    @router.message(Command("start", "menu"))
    async def cmd_start(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
    ) -> None:
        if message.chat.type == "private":
            parts = (message.text or "").split(maxsplit=1)
            payload = parts[1].strip() if len(parts) == 2 else ""
            if payload and bot_id is not None and message.from_user is not None:
                from app.services.invitation_service import InvitationService

                async with session_factory() as session:
                    try:
                        res = await InvitationService(session).record_visit(
                            invite_code=payload,
                            telegram_user_id=message.from_user.id,
                            username=message.from_user.username,
                            first_name=message.from_user.first_name,
                            last_name=message.from_user.last_name,
                            bot_id=bot_id,
                        )
                    except AppError:
                        await message.answer("邀请链接无效或已停用。")
                        return
                await message.answer(
                    f"欢迎来到群组「{res.group_name}」积分红包互动！\n"
                    "请在已绑定的 Telegram 群组中参与活动。"
                )
                return
            await message.answer("请在已绑定的 Telegram 群组中使用本互动 Bot。")
            return
        await _ensure_identified(message.from_user, session_factory, bot_id, bound_group)
        group_label = bound_group.group_name if bound_group is not None else message.chat.title or ""
        await message.answer(
            f"🧧 积分红包互动\n群组：{group_label}",
            reply_markup=build_group_main_menu(),
        )

    @router.message(Command("send"))
    async def cmd_send_packet(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
        bot_manager: Any = None,
    ) -> None:
        if message.chat.type == "private" or bound_group is None:
            await message.answer("请在已绑定的 Telegram 群组中发送红包。")
            return
        user_id = await _ensure_identified(message.from_user, session_factory, bot_id, bound_group)
        if user_id is None:
            return
        parts = (message.text or "").split()
        if len(parts) < 2:
            await message.answer("用法：/send <总积分> [份数] [有效分钟数]")
            return
        raw_amount = parts[1]
        raw_count = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else None
        raw_expire = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else None
        idem_key = f"grp_cmd_send:{bot_id}:{message.chat.id}:{message.message_id}"
        async with session_factory() as session:
            try:
                pkt = await PacketService(session, publisher=bot_manager).create_packet(
                    creator_user_id=user_id,
                    group_id=bound_group.id,
                    packet_type=PacketType.NORMAL,
                    total_points=raw_amount,
                    total_count=raw_count,
                    expire_minutes=raw_expire,
                    idempotency_key=idem_key,
                    bot_id=bot_id,
                    auto_publish=True,
                    source_info={"channel": "group_bot_cmd", "bot_id": bot_id},
                )
            except AppError as exc:
                await message.answer(f"发送失败：{exc.message}")
                return
        await message.answer(
            f"✅ 红包创建成功：{pkt.packet_no}（状态：{pkt.status.value}）"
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

    @router.callback_query(F.data == "grp:packet:create")
    async def cb_packet_create_start(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
    ) -> None:
        if bound_group is None:
            await callback.answer("当前群组未授权绑定此 Bot。", show_alert=True)
            return
        user_id = await _ensure_identified(
            callback.from_user, session_factory, bot_id, bound_group
        )
        if user_id is None:
            await callback.answer("无法识别用户身份。", show_alert=True)
            return
        async with session_factory() as session:
            allowed = await PermissionService(session).check_group_permission(
                bound_group.id,
                user_id,
                GroupPermissionCode.PACKET_CREATE,
            )
            if not allowed:
                await callback.answer("无 PACKET_CREATE 发包权限。", show_alert=True)
                return
            config = await GroupService(session).get_group_config(bound_group.id)
            if not config.enable_normal_packet:
                await callback.answer("当前群组未开启普通红包功能。", show_alert=True)
                return
        await state.clear()
        await state.update_data(group_id=bound_group.id, creator_user_id=user_id)
        await state.set_state(CreatePacketStates.waiting_amount)
        if callback.message is not None:
            await callback.message.answer(
                f"请输入红包总积分（范围 {format_points(config.min_packet_amount)} ~ "
                f"{format_points(config.max_packet_amount)}；普通用户仅限整数）："
            )
        await callback.answer()

    @router.message(CreatePacketStates.waiting_amount)
    async def msg_packet_amount(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
    ) -> None:
        if bound_group is None:
            return
        user_id = await _ensure_identified(message.from_user, session_factory, bot_id, bound_group)
        data = await state.get_data()
        if user_id != data.get("creator_user_id"):
            return
        try:
            parsed = parse_decimal_amount(message.text or "", field_name="红包总积分")
        except AppError as exc:
            await message.answer(f"金额无效：{exc.message}，请重新输入：")
            return
        await state.update_data(total_points=format_points(parsed))
        await state.set_state(CreatePacketStates.waiting_count)
        await message.answer("请输入红包份数：")

    @router.message(CreatePacketStates.waiting_count)
    async def msg_packet_count(
        message: Message,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
    ) -> None:
        if bound_group is None:
            return
        user_id = await _ensure_identified(message.from_user, session_factory, bot_id, bound_group)
        data = await state.get_data()
        if user_id != data.get("creator_user_id"):
            return
        raw = (message.text or "").strip()
        if not raw.isascii() or not raw.isdigit() or int(raw) < 1:
            await message.answer("请输入大于等于 1 的整数份数：")
            return
        total_count = int(raw)
        token = secrets.token_hex(8)
        await state.update_data(total_count=total_count, confirm_token=token)
        await state.set_state(CreatePacketStates.confirming)
        total_points = Decimal(str(data["total_points"]))
        await message.answer(
            "🧧 发送积分红包预览\n\n"
            f"群组：{bound_group.group_name}\n"
            f"总积分：{format_points(total_points)}\n"
            f"红包份数：{total_count}\n"
            "是否确认发送？",
            reply_markup=build_confirm_packet_keyboard(token),
        )

    @router.callback_query(F.data.startswith("grp:pkt:create_confirm:"))
    async def cb_packet_create_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        state: FSMContext,
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
        bot_manager: Any = None,
    ) -> None:
        if bound_group is None:
            await callback.answer("当前群组未授权绑定此 Bot。", show_alert=True)
            return
        token = (callback.data or "").split(":")[3]
        data = await state.get_data()
        if data.get("confirm_token") != token:
            await callback.answer("该操作已处理或已取消。", show_alert=True)
            return
        user_id = await _ensure_identified(
            callback.from_user, session_factory, bot_id, bound_group
        )
        if user_id != data.get("creator_user_id"):
            await callback.answer("仅发起者本人可以确认发送。", show_alert=True)
            return
        total_points = str(data["total_points"])
        total_count = int(data["total_count"])
        await state.clear()
        async with session_factory() as session:
            try:
                pkt = await PacketService(session, publisher=bot_manager).create_packet(
                    creator_user_id=user_id,
                    group_id=bound_group.id,
                    packet_type=PacketType.NORMAL,
                    total_points=total_points,
                    total_count=total_count,
                    idempotency_key=f"grp_fsm_send:{token}",
                    bot_id=bot_id,
                    auto_publish=True,
                    source_info={"channel": "group_bot_fsm", "bot_id": bot_id},
                )
            except AppError as exc:
                if callback.message is not None:
                    await callback.message.answer(f"发送失败：{exc.message}")
                await callback.answer()
                return
        if callback.message is not None:
            await callback.message.answer(f"✅ 红包已提交：{pkt.packet_no}（{pkt.status.value}）")
        await callback.answer()

    @router.callback_query(F.data == "grp:pkt:create_cancel")
    async def cb_packet_create_cancel(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        if callback.message is not None:
            await callback.message.answer("已取消发送红包。")
        await callback.answer()

    @router.callback_query(F.data == "grp:packet:current")
    async def cb_packet_current(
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
            result = await PacketService(session).list_packets(
                group_id=bound_group.id,
                active_only=True,
                page=1,
                page_size=5,
            )
        if not result.items:
            if callback.message is not None:
                await callback.message.answer("当前暂无进行中的积分红包。")
            await callback.answer()
            return
        lines = ["🧧 当前进行中的红包"]
        for pkt in result.items:
            lines.append(
                f"• {pkt.packet_no} | 发布者：{pkt.creator_public_display} | "
                f"已领 {pkt.claimed_count}/{pkt.total_count} | "
                f"剩余 {format_points(pkt.remaining_points)}"
            )
        if callback.message is not None:
            await callback.message.answer(
                "\n".join(lines),
                reply_markup=build_active_packets_keyboard(result.items),
            )
        await callback.answer()

    @router.callback_query(F.data == "grp:records")
    async def cb_group_records(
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
            result = await PacketService(session).list_packets(
                group_id=bound_group.id,
                page=1,
                page_size=5,
            )
        if not result.items:
            text = "暂无群组红包记录。"
        else:
            lines = ["📜 群组最近红包记录"]
            for pkt in result.items:
                lines.append(
                    f"• {pkt.packet_no} | {pkt.creator_public_display} | "
                    f"总 {format_points(pkt.total_points)} | {pkt.claimed_count}/{pkt.total_count} | {pkt.status.value}"
                )
            text = "\n".join(lines)
        if callback.message is not None:
            await callback.message.answer(text)
        await callback.answer()

    @router.callback_query(F.data.startswith("grp:pkt:claim:"))
    async def cb_packet_claim(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
        bot_manager: Any = None,
    ) -> None:
        if bound_group is None:
            await callback.answer("当前群组未授权绑定此 Bot。", show_alert=True)
            return
        try:
            packet_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的红包参数。", show_alert=True)
            return
        user_id = await _ensure_identified(
            callback.from_user, session_factory, bot_id, bound_group
        )
        if user_id is None:
            await callback.answer("无法识别用户身份。", show_alert=True)
            return
        idem_key = f"grp_claim:{bot_id}:{packet_id}:{callback.id}"
        async with session_factory() as session:
            try:
                res = await ClaimService(
                    session,
                    publisher=bot_manager,
                    offer_notifier=bot_manager,
                ).claim_packet(
                    packet_id=packet_id,
                    claimer_user_id=user_id,
                    idempotency_key=idem_key,
                    bot_id=bot_id,
                    telegram_chat_id=bound_group.telegram_chat_id,
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        if res.claim_status == ClaimStatus.FROZEN:
            await callback.answer(
                f"🎉 领取成功！获得 {format_points(res.claim_points)} 积分（暂冻结，本轮锁定后解冻）",
                show_alert=True,
            )
            return
        await callback.answer(
            f"🎉 领取成功！获得 {format_points(res.claim_points)} 积分",
            show_alert=True,
        )

    @router.callback_query(F.data.startswith("grp:pkt:progress:"))
    async def cb_packet_progress(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
    ) -> None:
        if bound_group is None:
            await callback.answer("当前群组未授权绑定此 Bot。", show_alert=True)
            return
        try:
            packet_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的红包参数。", show_alert=True)
            return
        await _ensure_identified(callback.from_user, session_factory, bot_id, bound_group)
        round_info = None
        best_info = None
        async with session_factory() as session:
            try:
                pkt = await PacketService(session).get_packet(packet_id)
                claims = await ClaimService(session).list_packet_claims(
                    packet_id, page=1, page_size=20
                )
                round_service = RoundService(session)
                round_info = await round_service.get_round_by_packet_id(packet_id)
                if round_info is not None:
                    best_info = await round_service.get_best_candidate(round_info.id)
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        lines = [
            "🧧 红包领取记录",
            f"编号：{pkt.packet_no} | 状态：{pkt.status.value}",
            f"已领取：{pkt.claimed_count}/{pkt.total_count} | 剩余积分：{format_points(pkt.remaining_points)}",
        ]
        if round_info is not None:
            lines.append(
                f"礼包轮次：{round_info.round_no} | 轮次状态：{round_info.round_status.value} "
                f"| 下一轮状态：{round_info.next_round_status.value}"
            )
            if best_info is not None and best_info.display_text:
                lines.append("")
                lines.append(best_info.display_text)
        lines.append("")
        if not claims.items:
            lines.append("暂无领取记录。")
        else:
            for item in claims.items:
                lines.append(item.display_text)
        reply_markup = (
            build_round_progress_keyboard(
                packet_id,
                round_info.id,
                is_active=(round_info.round_status == RoundStatus.ACTIVE),
            )
            if round_info is not None
            else None
        )
        if callback.message is not None:
            await callback.message.answer("\n".join(lines), reply_markup=reply_markup)
        await callback.answer()

    @router.callback_query(F.data.startswith("rnd:lock:"))
    async def cb_round_early_lock(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
        bot_manager: Any = None,
    ) -> None:
        if bound_group is None:
            await callback.answer("当前群组未授权绑定此 Bot。", show_alert=True)
            return
        try:
            round_id = int((callback.data or "").split(":")[2])
        except (IndexError, ValueError):
            await callback.answer("无效的轮次参数。", show_alert=True)
            return
        user_id = await _ensure_identified(
            callback.from_user, session_factory, bot_id, bound_group
        )
        if user_id is None:
            await callback.answer("无法识别用户身份。", show_alert=True)
            return
        async with session_factory() as session:
            try:
                rnd = await RoundService(
                    session,
                    publisher=bot_manager,
                    offer_notifier=bot_manager,
                ).early_lock_round(
                    round_id=round_id,
                    actor_user_id=user_id,
                    source_info={"channel": "group_bot", "bot_id": bot_id},
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        if callback.message is not None:
            lines = [
                f"🔒 轮次 {rnd.round_no} 已锁定并完成结算",
                f"轮次状态：{rnd.round_status.value} | 下一轮状态：{rnd.next_round_status.value}",
            ]
            if rnd.best_display_text:
                lines.append(rnd.best_display_text)
            await callback.message.answer("\n".join(lines))
        await callback.answer("已提前锁定并结算。", show_alert=True)

    @router.callback_query(F.data.startswith("rnd:next:confirm:"))
    async def cb_next_round_confirm(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
        bot_manager: Any = None,
    ) -> None:
        if bound_group is None:
            await callback.answer("当前群组未授权绑定此 Bot。", show_alert=True)
            return
        try:
            round_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的轮次参数。", show_alert=True)
            return
        user_id = await _ensure_identified(
            callback.from_user, session_factory, bot_id, bound_group
        )
        if user_id is None:
            await callback.answer("无法识别用户身份。", show_alert=True)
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
                    idempotency_key=f"grp_next_confirm:{bot_id}:{round_id}:{callback.id}",
                    auto_publish=True,
                    source_info={"channel": "group_bot_fallback", "bot_id": bot_id},
                )
            except AppError as exc:
                await callback.answer(exc.message, show_alert=True)
                return
        if callback.message is not None:
            await callback.message.answer(
                f"✅ 已确认创建下一轮礼包：{res.next_round.round_no}\n"
                f"红包编号：{res.packet.packet_no} | 金额：{format_points(res.next_round.total_amount)}\n"
                f"上一轮状态：{res.parent_round.round_status.value} / {res.parent_round.next_round_status.value}"
            )
        await callback.answer("已确认创建下一轮礼包。")

    @router.callback_query(F.data.startswith("rnd:next:decline:"))
    async def cb_next_round_decline(
        callback: CallbackQuery,
        session_factory: async_sessionmaker[AsyncSession],
        bot_id: int | None = None,
        bound_group: TelegramGroup | None = None,
        bot_manager: Any = None,
    ) -> None:
        if bound_group is None:
            await callback.answer("当前群组未授权绑定此 Bot。", show_alert=True)
            return
        try:
            round_id = int((callback.data or "").split(":")[3])
        except (IndexError, ValueError):
            await callback.answer("无效的轮次参数。", show_alert=True)
            return
        user_id = await _ensure_identified(
            callback.from_user, session_factory, bot_id, bound_group
        )
        if user_id is None:
            await callback.answer("无法识别用户身份。", show_alert=True)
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
                f"已记录不参与下一轮（轮次状态：{res.round_status.value} / 下一轮状态：{res.next_round_status.value}）。"
            )
        await callback.answer("已放弃下一轮。")

    return router
