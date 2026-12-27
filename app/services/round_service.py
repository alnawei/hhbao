"""Domain service for gift rounds, best claimant ranking/locking, settlement, next-round offers, and recovery."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import secrets
from typing import Any, Protocol

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AccountFrozenError,
    ConflictError,
    IdempotencyConflictError,
    InsufficientBalanceError,
    InvalidStateTransitionError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.logging import get_logger
from app.models.enums import (
    ActivityType,
    BotStatus,
    BotType,
    ClaimStatus,
    FundingSourceType,
    GroupPermissionCode,
    GroupStatus,
    LockTriggerType,
    NextRoundOfferChannel,
    NextRoundStatus,
    PacketStatus,
    PacketType,
    PointTransactionType,
    RoundEventType,
    RoundStatus,
    ScheduledTaskType,
    UserStatus,
)
from app.models.packet import RedPacket
from app.models.round import GiftRound
from app.models.user import User
from app.repositories.audit_repository import AuditRepository
from app.repositories.bot_repository import BotRepository
from app.repositories.group_repository import GroupRepository
from app.repositories.packet_repository import PacketRepository
from app.repositories.point_repository import PointRepository
from app.repositories.round_repository import RoundRepository
from app.repositories.task_repository import TaskRepository
from app.repositories.user_repository import UserRepository
from app.schemas.packet import PacketClaimResponse
from app.schemas.round import (
    NextRoundConfirmResponse,
    NextRoundDeclineResponse,
    RoundBestCandidateResponse,
    RoundDetailResponse,
    RoundEventItem,
    RoundEventListResponse,
    RoundExpireResponse,
    RoundListResponse,
)
from app.services.group_service import _serialize_config
from app.services.packet_service import (
    MAX_PUBLISH_RETRIES,
    TelegramPacketPublisher,
    _generate_packet_no,
    build_packet_card_keyboard,
    render_packet_card_text,
)
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.staff_fund_service import StaffFundService
from app.services.user_display_service import UserDisplayService
from app.utils.decimal_utils import TWO_PLACES, ZERO, format_points, parse_decimal_amount
from app.utils.packet_split import compute_next_random_share, validate_packet_share_bounds

logger = get_logger(__name__)

NEXT_ROUND_CONFIRM_TTL_MINUTES = 10
RULE_VERSION = "V1.3"


class RoundOfferNotifier(Protocol):
    """Best-effort private chat notifier returning message_id on success or None on failure."""

    async def send_private_offer_message(
        self,
        *,
        telegram_user_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> int | None: ...


def generate_round_no() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return f"RND{stamp}{secrets.token_hex(4).upper()}"


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _validate_key(idempotency_key: str) -> str:
    clean = idempotency_key.strip()
    if not clean:
        raise ValidationError("idempotency_key is required")
    if len(clean) > 100:
        raise ValidationError("idempotency_key must be at most 100 characters")
    return clean


def build_next_round_offer_keyboard(round_id: int) -> InlineKeyboardMarkup:
    """Build [确认创建] / [暂不参与] buttons for private or group-fallback offer."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="确认创建", callback_data=f"rnd:next:confirm:{round_id}"
                ),
                InlineKeyboardButton(
                    text="暂不参与", callback_data=f"rnd:next:decline:{round_id}"
                ),
            ]
        ]
    )


def build_round_progress_keyboard(
    packet_id: int,
    round_id: int,
    *,
    is_active: bool,
) -> InlineKeyboardMarkup:
    """Build packet card keyboard with optional [提前锁定] button for active gift rounds."""
    rows: list[list[InlineKeyboardButton]] = []
    main_row: list[InlineKeyboardButton] = []
    if is_active:
        main_row.append(
            InlineKeyboardButton(text="立即领取", callback_data=f"grp:pkt:claim:{packet_id}")
        )
    main_row.append(
        InlineKeyboardButton(text="查看进度", callback_data=f"grp:pkt:progress:{packet_id}")
    )
    rows.append(main_row)
    if is_active:
        rows.append(
            [InlineKeyboardButton(text="提前锁定", callback_data=f"rnd:lock:{round_id}")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _render_next_round_offer_text(
    *,
    best_claim_points: Decimal,
    total_amount: Decimal,
    default_count: int,
    default_expire_minutes: int,
    group_name: str,
) -> str:
    return (
        "🌟 恭喜获得本轮最高领取积分。\n\n"
        f"群组：{group_name}\n"
        f"本轮领取积分：{format_points(best_claim_points)}\n"
        f"上一轮礼包总额：{format_points(total_amount)}\n\n"
        "是否愿意自愿创建下一轮积分礼包？\n\n"
        f"下一轮礼包总额（固定等于上一轮总额，不可修改）：{format_points(total_amount)}\n"
        f"需要使用个人可用积分：{format_points(total_amount)}\n"
        f"默认份数：{default_count}\n"
        f"默认有效期：{default_expire_minutes} 分钟\n"
        f"确认有效期：{NEXT_ROUND_CONFIRM_TTL_MINUTES} 分钟"
    )


class RoundService:
    """Full lifecycle manager for gift rounds separating round_status and next_round_status."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        publisher: TelegramPacketPublisher | None = None,
        offer_notifier: RoundOfferNotifier | None = None,
    ) -> None:
        self._session = session
        self._round_repo = RoundRepository(session)
        self._packet_repo = PacketRepository(session)
        self._group_repo = GroupRepository(session)
        self._bot_repo = BotRepository(session)
        self._user_repo = UserRepository(session)
        self._point_repo = PointRepository(session)
        self._point_service = PointService(session)
        self._staff_fund_service = StaffFundService(session)
        self._perm_service = PermissionService(session)
        self._task_repo = TaskRepository(session)
        self._audit_repo = AuditRepository(session)
        self._publisher = publisher
        self._offer_notifier = offer_notifier

    async def _build_round_detail(
        self,
        gift_round: GiftRound,
        packet: RedPacket,
        group_name: str,
        *,
        is_duplicate: bool = False,
    ) -> RoundDetailResponse:
        await self._session.refresh(gift_round, attribute_names=["updated_at"])
        total_amt = Decimal(gift_round.total_amount).quantize(TWO_PLACES)
        claimed_pts = Decimal(packet.claimed_points).quantize(TWO_PLACES)
        best_display_text: str | None = None
        if gift_round.best_claim_id is not None and gift_round.best_user_id is not None:
            best_claim_row = await self._round_repo.get_best_claim_for_round(gift_round.id)
            if best_claim_row is not None:
                best_claim, best_user = best_claim_row
                is_locked = gift_round.round_status in {
                    RoundStatus.BEST_LOCKED.value,
                    RoundStatus.SUCCESS.value,
                    RoundStatus.COMPLETED.value,
                }
                best_display_text = UserDisplayService.get_best_user_display(
                    best_user.telegram_user_id,
                    best_claim.first_name_snapshot,
                    Decimal(best_claim.claim_points),
                    is_locked=is_locked,
                )
        return RoundDetailResponse(
            id=gift_round.id,
            round_no=gift_round.round_no,
            packet_id=gift_round.packet_id,
            packet_no=packet.packet_no,
            group_id=gift_round.group_id,
            group_name=group_name,
            staff_id=gift_round.staff_id,
            funding_source_type=FundingSourceType(gift_round.funding_source_type),
            funding_source_id=gift_round.funding_source_id,
            total_amount=total_amt,
            total_count=packet.total_count,
            claimed_count=packet.claimed_count,
            claimed_points=claimed_pts,
            remaining_points=(total_amt - claimed_pts).quantize(TWO_PLACES),
            round_status=RoundStatus(gift_round.round_status),
            next_round_status=NextRoundStatus(gift_round.next_round_status),
            next_round_offer_expires_at=gift_round.next_round_offer_expires_at,
            next_round_offer_channel=NextRoundOfferChannel(gift_round.next_round_offer_channel)
            if gift_round.next_round_offer_channel
            else None,
            next_round_offer_message_id=gift_round.next_round_offer_message_id,
            lock_trigger_type=LockTriggerType(gift_round.lock_trigger_type)
            if gift_round.lock_trigger_type
            else None,
            locked_by_user_id=gift_round.locked_by_user_id,
            parent_round_id=gift_round.parent_round_id,
            next_round_id=gift_round.next_round_id,
            best_user_id=gift_round.best_user_id,
            best_claim_id=gift_round.best_claim_id,
            best_claim_points=Decimal(gift_round.best_claim_points).quantize(TWO_PLACES)
            if gift_round.best_claim_points is not None
            else None,
            best_display_text=best_display_text,
            started_at=gift_round.started_at,
            expires_at=gift_round.expires_at,
            locked_at=gift_round.locked_at,
            ended_at=gift_round.ended_at,
            created_at=gift_round.created_at,
            updated_at=gift_round.updated_at,
            is_duplicate=is_duplicate,
        )

    async def _get_detail(
        self, round_id: int, *, is_duplicate: bool = False
    ) -> RoundDetailResponse:
        row = await self._round_repo.get_detail_row(round_id)
        if row is None:
            raise NotFoundError(f"Gift round {round_id} not found")
        return await self._build_round_detail(
            row[0], row[1], row[2], is_duplicate=is_duplicate
        )

    async def _lock_round_in_tx(
        self,
        *,
        gift_round: GiftRound,
        packet: RedPacket,
        trigger_type: LockTriggerType,
        locked_by_user_id: int | None,
        now: datetime,
    ) -> None:
        """Transition ACTIVE -> BEST_LOCKED, freeze immutable GiftRoundResult, emit events."""
        best_row = await self._round_repo.get_best_claim_for_round(gift_round.id)
        if best_row is None:
            raise ValidationError("0 人领取时禁止锁定最佳领取者。")
        best_claim, best_user = best_row
        best_points = Decimal(best_claim.claim_points).quantize(TWO_PLACES)

        gift_round.best_user_id = best_user.id
        gift_round.best_claim_id = best_claim.id
        gift_round.best_claim_points = best_points
        gift_round.lock_trigger_type = trigger_type.value
        gift_round.locked_by_user_id = locked_by_user_id
        gift_round.locked_at = now
        gift_round.round_status = RoundStatus.BEST_LOCKED.value
        packet.status = PacketStatus.SETTLING.value

        evidence = {
            "best_claim_id": best_claim.id,
            "best_user_id": best_user.id,
            "first_name_snapshot": best_claim.first_name_snapshot,
            "best_claim_points": format_points(best_points),
            "claimed_count": packet.claimed_count,
            "total_count": packet.total_count,
            "trigger_type": trigger_type.value,
            "locked_by_user_id": locked_by_user_id,
            "rule_version": RULE_VERSION,
        }
        await self._round_repo.create_result(
            round_id=gift_round.id,
            best_user_id=best_user.id,
            best_claim_id=best_claim.id,
            best_claim_points=best_points,
            rule_version=RULE_VERSION,
            lock_trigger_type=trigger_type.value,
            locked_by_user_id=locked_by_user_id,
            lock_evidence=evidence,
            determined_at=now,
        )
        await self._round_repo.append_event(
            round_id=gift_round.id,
            event_type=RoundEventType.ROUND_LOCKED,
            event_data=evidence,
            idempotency_key=f"evt:round_locked:{gift_round.id}",
        )
        await self._round_repo.append_event(
            round_id=gift_round.id,
            event_type=RoundEventType.BEST_USER_SELECTED,
            event_data=evidence,
            idempotency_key=f"evt:best_selected:{gift_round.id}",
        )
        await self._task_repo.cancel_pending_tasks(
            task_type=ScheduledTaskType.ROUND_EXPIRE,
            reference_id=gift_round.id,
        )
        await self._task_repo.enqueue_task(
            task_type=ScheduledTaskType.ROUND_RECOVERY,
            reference_id=gift_round.id,
            idempotency_key=f"task:round_recovery:{gift_round.id}",
            scheduled_at=now + timedelta(seconds=30),
            payload={"round_no": gift_round.round_no},
        )

    async def claim_round(
        self,
        *,
        round_id: int | None = None,
        packet_id: int | None = None,
        claimer_user_id: int,
        idempotency_key: str,
        bot_id: int | None = None,
        telegram_chat_id: int | None = None,
        now: datetime | None = None,
    ) -> PacketClaimResponse:
        """Claim one frozen share inside a gift round with strict dual eligibility check."""
        clean_key = _validate_key(idempotency_key)
        current_now = _normalize_utc(now) if now is not None else datetime.now(UTC)

        claimer = await self._user_repo.get_by_id(claimer_user_id)
        if claimer is None:
            raise NotFoundError(f"User {claimer_user_id} not found")
        if claimer.status != UserStatus.ACTIVE.value:
            raise AccountFrozenError("账户当前处于冻结状态，无法参与活动。")

        # Lock GiftRound FIRST -> RedPacket SECOND -> PointAccount THIRD
        if round_id is not None:
            gift_round = await self._round_repo.get_by_id_for_update(round_id)
        elif packet_id is not None:
            gift_round = await self._round_repo.get_by_packet_id_for_update(packet_id)
        else:
            raise ValidationError("Either round_id or packet_id is required")
        if gift_round is None:
            raise NotFoundError("Gift round not found")

        packet = await self._packet_repo.get_by_id_for_update(gift_round.packet_id)
        assert packet is not None

        group = await self._group_repo.get_by_id(gift_round.group_id)
        if group is None or group.status != GroupStatus.ACTIVE.value:
            raise PermissionDeniedError("群组未处于有效状态。")
        if bot_id is not None and group.interaction_bot_id != bot_id:
            raise PermissionDeniedError("当前群组未授权绑定此 Bot。")
        if telegram_chat_id is not None and group.telegram_chat_id != telegram_chat_id:
            raise PermissionDeniedError("请求群组与礼包所属群组不匹配。")

        existing_by_key = await self._packet_repo.get_claim_by_idempotency_key(clean_key)
        if existing_by_key is not None:
            if (
                existing_by_key.packet_id != packet.id
                or existing_by_key.user_id != claimer.id
            ):
                raise IdempotencyConflictError(
                    "idempotency_key already used for a different claim",
                    details={"idempotency_key": clean_key},
                )
            remaining = (
                Decimal(packet.total_points) - Decimal(packet.claimed_points)
            ).quantize(TWO_PLACES)
            return PacketClaimResponse(
                claim_id=existing_by_key.id,
                packet_id=packet.id,
                packet_no=packet.packet_no,
                user_id=claimer.id,
                first_name_snapshot=existing_by_key.first_name_snapshot,
                public_display=UserDisplayService.get_claim_display(
                    claimer.telegram_user_id,
                    existing_by_key.first_name_snapshot,
                    Decimal(existing_by_key.claim_points),
                ),
                claim_points=Decimal(existing_by_key.claim_points).quantize(TWO_PLACES),
                claim_status=ClaimStatus(existing_by_key.claim_status),
                claimed_at=existing_by_key.claimed_at,
                released_at=existing_by_key.released_at,
                packet_status=PacketStatus(packet.status),
                claimed_count=packet.claimed_count,
                total_count=packet.total_count,
                remaining_points=remaining,
                is_duplicate=True,
            )

        if (
            gift_round.round_status != RoundStatus.ACTIVE.value
            or packet.status != PacketStatus.ACTIVE.value
            or current_now >= _normalize_utc(gift_round.expires_at)
            or packet.claimed_count >= packet.total_count
        ):
            raise ConflictError("本轮礼包已经结束。")

        existing_user_claim = await self._packet_repo.get_claim_by_packet_and_user(
            packet.id, claimer.id
        )
        if existing_user_claim is not None:
            raise ConflictError("你已经领取过本轮礼包。")

        # Lock claimer PointAccount THIRD and enforce DUAL eligibility check
        account = await self._point_repo.get_account_for_update(claimer.id)
        available = Decimal(account.available_balance).quantize(TWO_PLACES)
        threshold = Decimal(
            str(packet.config_snapshot.get("participation_balance_threshold", "0.00"))
        ).quantize(TWO_PLACES)
        round_total = Decimal(gift_round.total_amount).quantize(TWO_PLACES)

        if threshold > ZERO and available <= threshold:
            raise InsufficientBalanceError(
                "可用积分不足，无法参与本轮礼包接龙（需同时满足群组参与门槛且可用积分不低于当前轮次总额）。",
                details={
                    "available_balance": format_points(available),
                    "threshold": format_points(threshold),
                    "round_total_amount": format_points(round_total),
                },
            )
        if available < round_total:
            raise InsufficientBalanceError(
                "可用积分不足，无法参与本轮礼包接龙（需同时满足群组参与门槛且可用积分不低于当前轮次总额）。",
                details={
                    "available_balance": format_points(available),
                    "round_total_amount": format_points(round_total),
                },
            )

        remaining_points = (
            Decimal(packet.total_points) - Decimal(packet.claimed_points)
        ).quantize(TWO_PLACES)
        remaining_count = packet.total_count - packet.claimed_count
        share = compute_next_random_share(remaining_points, remaining_count)
        first_name_snapshot = UserDisplayService.get_display_name(claimer.first_name)
        auto_locked = False

        try:
            freeze_res = await self._point_service.credit_frozen_points(
                user_id=claimer.id,
                amount=share,
                transaction_type=PointTransactionType.PACKET_CLAIM_FREEZE,
                idempotency_key=f"round_claim_freeze:{clean_key}",
                reason=f"参与礼包轮次 {gift_round.round_no} 领取冻结",
                reference_type="GIFT_ROUND",
                reference_id=gift_round.id,
                commit=False,
            )
            claim = await self._packet_repo.create_claim(
                packet_id=packet.id,
                round_id=gift_round.id,
                user_id=claimer.id,
                first_name_snapshot=first_name_snapshot,
                claim_points=share,
                claim_status=ClaimStatus.FROZEN.value,
                idempotency_key=clean_key,
                claimed_at=current_now,
                released_at=None,
            )
            packet.claimed_count += 1
            packet.claimed_points = (Decimal(packet.claimed_points) + share).quantize(TWO_PLACES)
            await self._user_repo.record_activity(
                user_id=claimer.id,
                activity_type=ActivityType.INTERACTION_ACTIVE,
                action_name="round_claim",
                bot_id=packet.bot_id,
                group_id=packet.group_id,
                event_data={
                    "round_id": gift_round.id,
                    "packet_id": packet.id,
                    "claim_points": format_points(share),
                },
            )

            await self._round_repo.append_event(
                round_id=gift_round.id,
                event_type=RoundEventType.CLAIM_CREATED,
                event_data={
                    "claim_id": claim.id,
                    "user_id": claimer.id,
                    "first_name_snapshot": first_name_snapshot,
                    "claim_points": format_points(share),
                },
                idempotency_key=f"evt:claim_created:{claim.id}",
            )
            await self._round_repo.append_event(
                round_id=gift_round.id,
                event_type=RoundEventType.CLAIM_FROZEN,
                event_data={
                    "claim_id": claim.id,
                    "user_id": claimer.id,
                    "claim_points": format_points(share),
                },
                point_transaction_id=freeze_res.transaction.id,
                idempotency_key=f"evt:claim_frozen:{claim.id}",
            )

            prev_best_claim_id = gift_round.best_claim_id
            best_row = await self._round_repo.get_best_claim_for_round(gift_round.id)
            if best_row is not None:
                best_claim, best_user = best_row
                if best_claim.id != prev_best_claim_id:
                    gift_round.best_user_id = best_user.id
                    gift_round.best_claim_id = best_claim.id
                    gift_round.best_claim_points = Decimal(best_claim.claim_points).quantize(
                        TWO_PLACES
                    )
                    await self._round_repo.append_event(
                        round_id=gift_round.id,
                        event_type=RoundEventType.BEST_CANDIDATE_UPDATED,
                        event_data={
                            "best_claim_id": best_claim.id,
                            "best_user_id": best_user.id,
                            "first_name_snapshot": best_claim.first_name_snapshot,
                            "best_claim_points": format_points(Decimal(best_claim.claim_points)),
                        },
                        idempotency_key=f"evt:best_cand:{gift_round.id}:{claim.id}",
                    )

            if packet.claimed_count >= packet.total_count:
                auto_locked = True
                await self._lock_round_in_tx(
                    gift_round=gift_round,
                    packet=packet,
                    trigger_type=LockTriggerType.ALL_CLAIMED,
                    locked_by_user_id=None,
                    now=current_now,
                )

            round_id_val = gift_round.id
            packet_id_val = packet.id
            packet_no_val = packet.packet_no
            claimed_count_val = packet.claimed_count
            total_count_val = packet.total_count
            remaining_after = (
                Decimal(packet.total_points) - Decimal(packet.claimed_points)
            ).quantize(TWO_PLACES)
            claim_id_val = claim.id
            claimed_at_val = claim.claimed_at
            target_bot_id = packet.bot_id
            target_chat_id = packet.telegram_chat_id
            target_message_id = packet.telegram_message_id
            expire_minutes = int(packet.config_snapshot.get("expire_minutes", 10))
            creator = await self._user_repo.get_by_id(packet.creator_user_id)
            creator_display = (
                UserDisplayService.get_public_user_display(
                    creator.telegram_user_id, creator.first_name
                )
                if creator is not None
                else UserDisplayService.get_public_user_display(None, None)
            )
            card_text = render_packet_card_text(packet, creator_display, expire_minutes)
            if best_row is not None and not auto_locked:
                card_text += "\n\n" + UserDisplayService.get_best_user_display(
                    best_row[1].telegram_user_id,
                    best_row[0].first_name_snapshot,
                    Decimal(best_row[0].claim_points),
                    is_locked=False,
                )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("你已经领取过本轮礼包。") from exc
        except Exception:
            await self._session.rollback()
            raise

        final_claim_status = ClaimStatus.FROZEN
        final_released_at = None
        final_packet_status = PacketStatus.ACTIVE

        if auto_locked:
            await self.settle_locked_round(round_id_val, now=current_now)
            final_claim_status = ClaimStatus.RELEASED
            final_released_at = current_now
            final_packet_status = PacketStatus.COMPLETED
        elif self._publisher is not None and target_message_id is not None:
            try:
                await self._publisher.edit_group_packet_message(
                    bot_id=target_bot_id,
                    chat_id=target_chat_id,
                    message_id=target_message_id,
                    text=card_text,
                    reply_markup=build_round_progress_keyboard(
                        packet_id_val, round_id_val, is_active=True
                    ),
                )
            except Exception as exc:
                logger.warning(
                    "round_claim_message_edit_failed",
                    round_id=round_id_val,
                    error_type=type(exc).__name__,
                )

        return PacketClaimResponse(
            claim_id=claim_id_val,
            packet_id=packet_id_val,
            packet_no=packet_no_val,
            user_id=claimer.id,
            first_name_snapshot=first_name_snapshot,
            public_display=UserDisplayService.get_claim_display(
                claimer.telegram_user_id,
                first_name_snapshot,
                share,
            ),
            claim_points=share,
            claim_status=final_claim_status,
            claimed_at=claimed_at_val,
            released_at=final_released_at,
            packet_status=final_packet_status,
            claimed_count=claimed_count_val,
            total_count=total_count_val,
            remaining_points=remaining_after,
            is_duplicate=False,
        )

    async def early_lock_round(
        self,
        *,
        round_id: int,
        actor_user_id: int,
        now: datetime | None = None,
        source_info: dict[str, Any] | None = None,
    ) -> RoundDetailResponse:
        """Early-lock an active gift round (creator or active admin with ROUND_MANAGE; >=1 claim)."""
        current_now = _normalize_utc(now) if now is not None else datetime.now(UTC)
        gift_round = await self._round_repo.get_by_id_for_update(round_id)
        if gift_round is None:
            raise NotFoundError(f"Gift round {round_id} not found")
        packet = await self._packet_repo.get_by_id_for_update(gift_round.packet_id)
        assert packet is not None

        if gift_round.round_status in {
            RoundStatus.BEST_LOCKED.value,
            RoundStatus.SUCCESS.value,
            RoundStatus.COMPLETED.value,
        }:
            if gift_round.round_status == RoundStatus.BEST_LOCKED.value:
                return await self.settle_locked_round(round_id, now=current_now)
            return await self._get_detail(round_id, is_duplicate=True)

        if gift_round.round_status != RoundStatus.ACTIVE.value:
            raise InvalidStateTransitionError(
                f"Cannot early-lock round in status {gift_round.round_status}"
            )

        if packet.claimed_count == 0:
            raise ValidationError("0 人领取时禁止提前锁定最佳领取者。")

        if actor_user_id == packet.creator_user_id:
            trigger = LockTriggerType.CREATOR_EARLY_LOCK
        elif (
            await self._bot_repo.is_active_admin_user_id(actor_user_id)
            and await self._perm_service.check_group_permission(
                gift_round.group_id,
                actor_user_id,
                GroupPermissionCode.ROUND_MANAGE,
            )
        ):
            trigger = LockTriggerType.ADMIN_EARLY_LOCK
        else:
            raise PermissionDeniedError("仅创建者或拥有 ROUND_MANAGE 权限的管理员可以提前锁定。")

        await self._lock_round_in_tx(
            gift_round=gift_round,
            packet=packet,
            trigger_type=trigger,
            locked_by_user_id=actor_user_id,
            now=current_now,
        )
        await self._audit_repo.record(
            action_type="ROUND_EARLY_LOCK",
            target_type="gift_round",
            target_id=gift_round.id,
            operator_id=actor_user_id,
            after_data={
                "round_no": gift_round.round_no,
                "trigger_type": trigger.value,
                "claimed_count": packet.claimed_count,
                "best_user_id": gift_round.best_user_id,
                "best_claim_points": format_points(Decimal(gift_round.best_claim_points)),
            },
            source_info=source_info,
        )
        await self._session.commit()
        return await self.settle_locked_round(round_id, now=current_now)

    async def settle_locked_round(
        self,
        round_id: int,
        *,
        now: datetime | None = None,
    ) -> RoundDetailResponse:
        """Idempotently release claimed frozen points, return unclaimed to staff fund, and offer next round."""
        current_now = _normalize_utc(now) if now is not None else datetime.now(UTC)

        # Phase A: DB settlement (BEST_LOCKED -> SUCCESS)
        gift_round = await self._round_repo.get_by_id_for_update(round_id)
        if gift_round is None:
            raise NotFoundError(f"Gift round {round_id} not found")
        packet = await self._packet_repo.get_by_id_for_update(gift_round.packet_id)
        assert packet is not None

        if gift_round.round_status == RoundStatus.COMPLETED.value:
            return await self._get_detail(round_id, is_duplicate=True)

        if gift_round.round_status == RoundStatus.BEST_LOCKED.value:
            frozen_claims = await self._round_repo.list_frozen_claims_for_round(gift_round.id)
            released_total = ZERO
            for claim in frozen_claims:
                claim_pts = Decimal(claim.claim_points).quantize(TWO_PLACES)
                rel_res = await self._point_service.release_frozen_points(
                    user_id=claim.user_id,
                    amount=claim_pts,
                    transaction_type=PointTransactionType.CLAIM_RELEASE,
                    idempotency_key=f"round_release:{gift_round.id}:{claim.id}",
                    reason=f"礼包轮次 {gift_round.round_no} 成功锁定解冻",
                    reference_type="GIFT_ROUND",
                    reference_id=gift_round.id,
                    credit_earned=True,
                    commit=False,
                )
                claim.claim_status = ClaimStatus.RELEASED.value
                claim.released_at = current_now
                released_total = (released_total + claim_pts).quantize(TWO_PLACES)
                await self._round_repo.append_event(
                    round_id=gift_round.id,
                    event_type=RoundEventType.CLAIM_RELEASED,
                    event_data={
                        "claim_id": claim.id,
                        "user_id": claim.user_id,
                        "amount": format_points(claim_pts),
                    },
                    point_transaction_id=rel_res.transaction.id,
                    idempotency_key=f"evt:claim_released:{claim.id}",
                )

            unclaimed = (
                Decimal(packet.total_points) - Decimal(packet.claimed_points)
            ).quantize(TWO_PLACES)
            if unclaimed > ZERO:
                sfr_res = await self._staff_fund_service.return_round_unclaimed(
                    staff_id=gift_round.staff_id,
                    amount=unclaimed,
                    idempotency_key=f"round_unclaimed:{gift_round.id}",
                    reference_id=gift_round.id,
                    reason=f"礼包轮次 {gift_round.round_no} 未领取余额退回工作人员礼包资金账户",
                    commit=False,
                )
                await self._round_repo.append_event(
                    round_id=gift_round.id,
                    event_type=RoundEventType.UNCLAIMED_BALANCE_RETURNED,
                    event_data={
                        "staff_id": gift_round.staff_id,
                        "amount": format_points(unclaimed),
                    },
                    staff_fund_record_id=sfr_res.record.id,
                    idempotency_key=f"evt:unclaimed_return:{gift_round.id}",
                )

            gift_round.round_status = RoundStatus.SUCCESS.value
            packet.status = PacketStatus.COMPLETED.value
            await self._task_repo.cancel_pending_tasks(
                task_type=ScheduledTaskType.ROUND_RECOVERY,
                reference_id=gift_round.id,
            )
            await self._audit_repo.record(
                action_type="ROUND_SETTLE_SUCCESS",
                target_type="gift_round",
                target_id=gift_round.id,
                operator_id=gift_round.locked_by_user_id,
                after_data={
                    "round_no": gift_round.round_no,
                    "released_claims_count": len(frozen_claims),
                    "released_total": format_points(released_total),
                    "unclaimed_returned": format_points(unclaimed),
                },
            )
            await self._session.commit()

        # Phase B: Announce locked winner + send next-round offer outside DB transaction
        row = await self._round_repo.get_detail_row(round_id)
        assert row is not None
        gift_round, packet, group_name = row
        if (
            gift_round.round_status == RoundStatus.SUCCESS.value
            and gift_round.next_round_status == NextRoundStatus.NOT_AVAILABLE.value
        ):
            best_row = await self._round_repo.get_best_claim_for_round(gift_round.id)
            if best_row is not None:
                best_claim, best_user = best_row
                best_pts = Decimal(best_claim.claim_points).quantize(TWO_PLACES)
                locked_text = UserDisplayService.get_best_user_display(
                    best_user.telegram_user_id,
                    best_claim.first_name_snapshot,
                    best_pts,
                    is_locked=True,
                ) + "\n\n本轮领取已经结束。"
                if self._publisher is not None:
                    try:
                        await self._publisher.send_group_packet_message(
                            bot_id=packet.bot_id,
                            chat_id=packet.telegram_chat_id,
                            text=locked_text,
                            reply_markup=build_packet_card_keyboard(packet.id, is_active=False),
                        )
                    except Exception as exc:
                        logger.warning(
                            "round_locked_announce_failed",
                            round_id=gift_round.id,
                            error_type=type(exc).__name__,
                        )

                config = await self._group_repo.get_config_by_group_id(gift_round.group_id)
                default_count = config.default_packet_count if config else packet.total_count
                default_expire = config.default_expire_minutes if config else 10
                offer_text = _render_next_round_offer_text(
                    best_claim_points=best_pts,
                    total_amount=Decimal(gift_round.total_amount).quantize(TWO_PLACES),
                    default_count=default_count,
                    default_expire_minutes=default_expire,
                    group_name=group_name,
                )
                offer_kb = build_next_round_offer_keyboard(gift_round.id)
                best_tg_uid = best_user.telegram_user_id
                target_bot_id = packet.bot_id
                target_chat_id = packet.telegram_chat_id

                channel = NextRoundOfferChannel.GROUP_FALLBACK
                offer_msg_id: int | None = None
                if self._offer_notifier is not None:
                    try:
                        offer_msg_id = await self._offer_notifier.send_private_offer_message(
                            telegram_user_id=best_tg_uid,
                            text=offer_text,
                            reply_markup=offer_kb,
                        )
                        if offer_msg_id is not None:
                            channel = NextRoundOfferChannel.PRIVATE_CHAT
                    except Exception as exc:
                        logger.warning(
                            "round_private_offer_failed_fallback_to_group",
                            round_id=gift_round.id,
                            error_type=type(exc).__name__,
                        )
                        offer_msg_id = None

                if offer_msg_id is None and self._publisher is not None:
                    try:
                        offer_msg_id = await self._publisher.send_group_packet_message(
                            bot_id=target_bot_id,
                            chat_id=target_chat_id,
                            text=(
                                f"{UserDisplayService.get_public_user_display(best_tg_uid, best_claim.first_name_snapshot)}\n"
                                + offer_text
                            ),
                            reply_markup=offer_kb,
                        )
                        channel = NextRoundOfferChannel.GROUP_FALLBACK
                    except Exception as exc:
                        logger.warning(
                            "round_group_fallback_offer_failed",
                            round_id=gift_round.id,
                            error_type=type(exc).__name__,
                        )

                gift_round = await self._round_repo.get_by_id_for_update(round_id)
                assert gift_round is not None
                if (
                    gift_round.round_status == RoundStatus.SUCCESS.value
                    and gift_round.next_round_status == NextRoundStatus.NOT_AVAILABLE.value
                ):
                    offer_expires = current_now + timedelta(
                        minutes=NEXT_ROUND_CONFIRM_TTL_MINUTES
                    )
                    gift_round.next_round_status = NextRoundStatus.OFFERED.value
                    gift_round.next_round_offer_expires_at = offer_expires
                    gift_round.next_round_offer_channel = channel.value
                    gift_round.next_round_offer_message_id = offer_msg_id
                    await self._round_repo.append_event(
                        round_id=gift_round.id,
                        event_type=RoundEventType.NEXT_ROUND_OFFERED,
                        event_data={
                            "best_user_id": gift_round.best_user_id,
                            "fixed_total_amount": format_points(Decimal(gift_round.total_amount)),
                            "channel": channel.value,
                            "message_id": offer_msg_id,
                            "expires_at": offer_expires.isoformat(),
                        },
                        idempotency_key=f"evt:next_offered:{gift_round.id}",
                    )
                    await self._task_repo.enqueue_task(
                        task_type=ScheduledTaskType.NEXT_ROUND_OFFER_EXPIRE,
                        reference_id=gift_round.id,
                        idempotency_key=f"task:next_offer_expire:{gift_round.id}",
                        scheduled_at=offer_expires,
                        payload={"round_no": gift_round.round_no},
                    )
                    await self._session.commit()

        return await self._get_detail(round_id)

    async def confirm_next_round(
        self,
        *,
        round_id: int,
        actor_user_id: int,
        requested_amount: Decimal | str | int | None = None,
        total_count: int | None = None,
        expire_minutes: int | None = None,
        idempotency_key: str,
        auto_publish: bool = True,
        now: datetime | None = None,
        source_info: dict[str, Any] | None = None,
    ) -> NextRoundConfirmResponse:
        """Best claimant voluntarily confirms next round at fixed parent total_amount."""
        _validate_key(idempotency_key)
        current_now = _normalize_utc(now) if now is not None else datetime.now(UTC)

        parent_round = await self._round_repo.get_by_id_for_update(round_id)
        if parent_round is None:
            raise NotFoundError(f"Gift round {round_id} not found")
        parent_packet = await self._packet_repo.get_by_id_for_update(parent_round.packet_id)
        assert parent_packet is not None

        if actor_user_id != parent_round.best_user_id:
            raise PermissionDeniedError("仅本轮最佳领取者本人可以确认创建下一轮礼包。")

        fixed_total = Decimal(parent_round.total_amount).quantize(TWO_PLACES)
        if requested_amount is not None:
            parsed_req = parse_decimal_amount(requested_amount, field_name="total_amount")
            if parsed_req != fixed_total:
                raise ValidationError(
                    "下一轮礼包总额固定等于上一轮礼包总额，不可修改。",
                    details={
                        "fixed_total_amount": format_points(fixed_total),
                        "requested_amount": format_points(parsed_req),
                    },
                )

        # Idempotent replay if child round already exists
        if parent_round.next_round_id is not None:
            child_detail = await self._get_detail(parent_round.next_round_id, is_duplicate=True)
            parent_detail = await self._get_detail(parent_round.id, is_duplicate=True)
            from app.services.packet_service import PacketService

            child_pkt = await PacketService(self._session).get_packet(child_detail.packet_id)
            return NextRoundConfirmResponse(
                parent_round=parent_detail,
                next_round=child_detail,
                packet=child_pkt,
                is_duplicate=True,
            )

        if (
            parent_round.round_status != RoundStatus.SUCCESS.value
            or parent_round.next_round_status != NextRoundStatus.OFFERED.value
        ):
            raise ConflictError("当前轮次不支持确认下一轮礼包。")

        if (
            parent_round.next_round_offer_expires_at is not None
            and current_now >= _normalize_utc(parent_round.next_round_offer_expires_at)
        ):
            parent_round.next_round_status = NextRoundStatus.DECLINED.value
            parent_round.round_status = RoundStatus.COMPLETED.value
            parent_round.ended_at = current_now
            await self._round_repo.append_event(
                round_id=parent_round.id,
                event_type=RoundEventType.NEXT_ROUND_DECLINED,
                event_data={"reason": "OFFER_TIMEOUT"},
                idempotency_key=f"evt:next_declined:{parent_round.id}",
            )
            await self._round_repo.append_event(
                round_id=parent_round.id,
                event_type=RoundEventType.ROUND_COMPLETED,
                event_data={"next_round_status": NextRoundStatus.DECLINED.value},
                idempotency_key=f"evt:round_completed:{parent_round.id}",
            )
            await self._session.commit()
            raise ConflictError("下一轮确认有效期（10 分钟）已过，已自动放弃。")

        best_user = await self._user_repo.get_by_id(actor_user_id)
        if best_user is None:
            raise NotFoundError(f"User {actor_user_id} not found")
        if best_user.status != UserStatus.ACTIVE.value:
            raise AccountFrozenError("账户当前处于冻结状态，无法创建下一轮礼包。")

        # Re-lock best user's PointAccount and verify available_balance >= fixed_total
        account = await self._point_repo.get_account_for_update(actor_user_id)
        if Decimal(account.available_balance).quantize(TWO_PLACES) < fixed_total:
            raise InsufficientBalanceError(
                "个人可用积分不足，无法创建下一轮礼包。",
                details={
                    "available_balance": format_points(Decimal(account.available_balance)),
                    "required_amount": format_points(fixed_total),
                },
            )

        group = await self._group_repo.get_by_id(parent_round.group_id)
        if group is None or group.status != GroupStatus.ACTIVE.value or group.interaction_bot_id is None:
            raise ConflictError("目标群组未处于有效绑定状态。")
        bound_bot = await self._bot_repo.get_by_id(group.interaction_bot_id)
        if (
            bound_bot is None
            or bound_bot.status != BotStatus.ACTIVE.value
            or bound_bot.bot_type != BotType.GROUP_INTERACTION.value
        ):
            raise ConflictError("目标群互动 Bot 未处于有效状态。")

        config = await self._group_repo.get_config_by_group_id(group.id)
        if config is None:
            raise NotFoundError(f"Configuration for group {group.id} not found")
        resolved_count = total_count if total_count is not None else config.default_packet_count
        if not (config.min_packet_count <= resolved_count <= config.max_packet_count):
            raise ValidationError(
                f"红包份数必须在 {config.min_packet_count} 至 {config.max_packet_count} 之间"
            )
        validate_packet_share_bounds(fixed_total, resolved_count)

        resolved_expire = (
            expire_minutes if expire_minutes is not None else config.default_expire_minutes
        )
        if (
            not (1 <= resolved_expire <= 1440)
            or not (config.min_expire_minutes <= resolved_expire <= config.max_expire_minutes)
        ):
            raise ValidationError("红包有效期超出群组允许范围（1 至 1440 分钟）")

        expires_at = current_now + timedelta(minutes=resolved_expire)
        snapshot = {**_serialize_config(config), "expire_minutes": resolved_expire}

        try:
            parent_round.next_round_status = NextRoundStatus.CONFIRMED.value
            await self._round_repo.append_event(
                round_id=parent_round.id,
                event_type=RoundEventType.NEXT_ROUND_ACCEPTED,
                event_data={
                    "best_user_id": actor_user_id,
                    "fixed_total_amount": format_points(fixed_total),
                },
                idempotency_key=f"evt:next_accepted:{parent_round.id}",
            )
            await self._task_repo.cancel_pending_tasks(
                task_type=ScheduledTaskType.NEXT_ROUND_OFFER_EXPIRE,
                reference_id=parent_round.id,
            )

            debit_res = await self._point_service.debit_available_points(
                user_id=actor_user_id,
                amount=fixed_total,
                transaction_type=PointTransactionType.NEXT_ROUND_CREATE,
                idempotency_key=f"next_round_debit:{parent_round.id}",
                reason=f"确认创建下一轮礼包（上一轮 {parent_round.round_no}）",
                reference_type="GIFT_ROUND",
                reference_id=parent_round.id,
                commit=False,
            )

            child_packet = await self._packet_repo.create_packet(
                packet_no=_generate_packet_no(),
                idempotency_key=f"next_pkt:{parent_round.id}",
                group_id=group.id,
                bot_id=bound_bot.id,
                telegram_chat_id=group.telegram_chat_id,
                creator_user_id=actor_user_id,
                packet_type=PacketType.NORMAL.value,
                funding_source_type=FundingSourceType.USER_ACCOUNT.value,
                funding_source_id=actor_user_id,
                total_points=fixed_total,
                total_count=resolved_count,
                status=PacketStatus.PENDING_PUBLISH.value,
                config_snapshot=snapshot,
                max_retries=MAX_PUBLISH_RETRIES,
                expires_at=expires_at,
            )
            child_round = await self._round_repo.create_round(
                round_no=generate_round_no(),
                packet_id=child_packet.id,
                group_id=group.id,
                staff_id=parent_round.staff_id,
                funding_source_type=FundingSourceType.USER_ACCOUNT.value,
                funding_source_id=actor_user_id,
                total_amount=fixed_total,
                expires_at=expires_at,
                parent_round_id=parent_round.id,
                round_status=RoundStatus.PENDING,
                next_round_status=NextRoundStatus.NOT_AVAILABLE,
            )
            parent_round.next_round_id = child_round.id
            await self._round_repo.append_event(
                round_id=child_round.id,
                event_type=RoundEventType.ROUND_CREATED,
                event_data={
                    "packet_id": child_packet.id,
                    "packet_no": child_packet.packet_no,
                    "parent_round_id": parent_round.id,
                    "total_amount": format_points(fixed_total),
                },
                point_transaction_id=debit_res.transaction.id,
                idempotency_key=f"evt:round_created:{child_round.id}",
            )
            await self._audit_repo.record(
                action_type="NEXT_ROUND_CREATE",
                target_type="gift_round",
                target_id=child_round.id,
                operator_id=actor_user_id,
                transaction_id=debit_res.transaction.id,
                after_data={
                    "parent_round_id": parent_round.id,
                    "next_round_id": child_round.id,
                    "packet_id": child_packet.id,
                    "total_amount": format_points(fixed_total),
                },
                source_info=source_info,
            )
            await self._session.commit()
            child_packet_id = child_packet.id
            child_round_id = child_round.id
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("下一轮礼包已存在，请勿重复创建。") from exc
        except Exception:
            await self._session.rollback()
            raise

        from app.services.packet_service import PacketService

        pkt_service = PacketService(self._session, publisher=self._publisher)
        if auto_publish and self._publisher is not None:
            child_pkt_resp = await pkt_service.publish_packet(child_packet_id, now=current_now)
        else:
            child_pkt_resp = await pkt_service.get_packet(child_packet_id)

        return NextRoundConfirmResponse(
            parent_round=await self._get_detail(parent_round.id),
            next_round=await self._get_detail(child_round_id),
            packet=child_pkt_resp,
            is_duplicate=False,
        )

    async def decline_next_round(
        self,
        *,
        round_id: int,
        actor_user_id: int | None = None,
        is_timeout: bool = False,
        now: datetime | None = None,
    ) -> NextRoundDeclineResponse:
        """Decline or expire a next-round offer without deducting points or altering best result."""
        current_now = _normalize_utc(now) if now is not None else datetime.now(UTC)
        gift_round = await self._round_repo.get_by_id_for_update(round_id)
        if gift_round is None:
            raise NotFoundError(f"Gift round {round_id} not found")

        if (
            gift_round.next_round_status == NextRoundStatus.DECLINED.value
            and gift_round.round_status == RoundStatus.COMPLETED.value
        ):
            return NextRoundDeclineResponse(
                round_id=gift_round.id,
                round_status=RoundStatus.COMPLETED,
                next_round_status=NextRoundStatus.DECLINED,
                is_timeout=is_timeout,
                is_duplicate=True,
            )

        if is_timeout and (
            gift_round.round_status == RoundStatus.COMPLETED.value
            or gift_round.next_round_status
            in {
                NextRoundStatus.CREATED.value,
                NextRoundStatus.FAILED.value,
                NextRoundStatus.DECLINED.value,
                NextRoundStatus.CONFIRMED.value,
            }
        ):
            return NextRoundDeclineResponse(
                round_id=gift_round.id,
                round_status=RoundStatus(gift_round.round_status),
                next_round_status=NextRoundStatus(gift_round.next_round_status),
                is_timeout=True,
                is_duplicate=True,
            )

        if not is_timeout and actor_user_id != gift_round.best_user_id:
            raise PermissionDeniedError("仅本轮最佳领取者本人可以拒绝下一轮邀请。")

        if (
            gift_round.round_status != RoundStatus.SUCCESS.value
            or gift_round.next_round_status != NextRoundStatus.OFFERED.value
        ):
            raise InvalidStateTransitionError(
                f"Cannot decline next round when round_status={gift_round.round_status}, next_round_status={gift_round.next_round_status}"
            )

        gift_round.next_round_status = NextRoundStatus.DECLINED.value
        gift_round.round_status = RoundStatus.COMPLETED.value
        gift_round.ended_at = current_now
        await self._task_repo.cancel_pending_tasks(
            task_type=ScheduledTaskType.NEXT_ROUND_OFFER_EXPIRE,
            reference_id=gift_round.id,
        )
        await self._round_repo.append_event(
            round_id=gift_round.id,
            event_type=RoundEventType.NEXT_ROUND_DECLINED,
            event_data={
                "reason": "OFFER_TIMEOUT" if is_timeout else "USER_DECLINED",
                "actor_user_id": actor_user_id,
            },
            idempotency_key=f"evt:next_declined:{gift_round.id}",
        )
        await self._round_repo.append_event(
            round_id=gift_round.id,
            event_type=RoundEventType.ROUND_COMPLETED,
            event_data={"next_round_status": NextRoundStatus.DECLINED.value},
            idempotency_key=f"evt:round_completed:{gift_round.id}",
        )
        await self._session.commit()
        return NextRoundDeclineResponse(
            round_id=gift_round.id,
            round_status=RoundStatus.COMPLETED,
            next_round_status=NextRoundStatus.DECLINED,
            is_timeout=is_timeout,
            is_duplicate=False,
        )

    async def expire_round(
        self,
        round_id: int,
        *,
        now: datetime | None = None,
    ) -> RoundExpireResponse:
        """Expire ACTIVE/EXPIRED/ROLLBACK round: refund frozen claims to users & unclaimed to staff fund."""
        current_now = _normalize_utc(now) if now is not None else datetime.now(UTC)
        gift_round = await self._round_repo.get_by_id_for_update(round_id)
        if gift_round is None:
            raise NotFoundError(f"Gift round {round_id} not found")
        packet = await self._packet_repo.get_by_id_for_update(gift_round.packet_id)
        assert packet is not None

        if gift_round.round_status in {
            RoundStatus.BEST_LOCKED.value,
            RoundStatus.SUCCESS.value,
            RoundStatus.COMPLETED.value,
            RoundStatus.REFUNDED.value,
        }:
            return RoundExpireResponse(
                round_id=gift_round.id,
                round_status=RoundStatus(gift_round.round_status),
                next_round_status=NextRoundStatus(gift_round.next_round_status),
                refunded_claims_count=0,
                refunded_claims_points=ZERO,
                unclaimed_returned_points=ZERO,
                is_duplicate=True,
            )

        if gift_round.round_status == RoundStatus.ACTIVE.value:
            if current_now < _normalize_utc(gift_round.expires_at):
                raise ValidationError("Gift round has not expired yet")
            gift_round.round_status = RoundStatus.EXPIRED.value
            packet.status = PacketStatus.EXPIRED.value
            await self._round_repo.append_event(
                round_id=gift_round.id,
                event_type=RoundEventType.ROUND_EXPIRED,
                event_data={"round_no": gift_round.round_no},
                idempotency_key=f"evt:round_expired:{gift_round.id}",
            )
            gift_round.round_status = RoundStatus.ROLLBACK.value
            packet.status = PacketStatus.SETTLING.value
            await self._round_repo.append_event(
                round_id=gift_round.id,
                event_type=RoundEventType.ROUND_ROLLBACK_STARTED,
                event_data={"round_no": gift_round.round_no},
                idempotency_key=f"evt:rollback_started:{gift_round.id}",
            )
        elif gift_round.round_status == RoundStatus.EXPIRED.value:
            gift_round.round_status = RoundStatus.ROLLBACK.value
            packet.status = PacketStatus.SETTLING.value
            await self._round_repo.append_event(
                round_id=gift_round.id,
                event_type=RoundEventType.ROUND_ROLLBACK_STARTED,
                event_data={"round_no": gift_round.round_no},
                idempotency_key=f"evt:rollback_started:{gift_round.id}",
            )
        elif gift_round.round_status != RoundStatus.ROLLBACK.value:
            raise InvalidStateTransitionError(
                f"Cannot expire round in status {gift_round.round_status}"
            )

        frozen_claims = await self._round_repo.list_frozen_claims_for_round(gift_round.id)
        refunded_total = ZERO
        for claim in frozen_claims:
            claim_pts = Decimal(claim.claim_points).quantize(TWO_PLACES)
            ref_res = await self._point_service.release_frozen_points(
                user_id=claim.user_id,
                amount=claim_pts,
                transaction_type=PointTransactionType.CLAIM_REFUND,
                idempotency_key=f"round_timeout_claim_refund:{gift_round.id}:{claim.id}",
                reason=f"礼包轮次 {gift_round.round_no} 超时退回本人可用余额",
                reference_type="GIFT_ROUND",
                reference_id=gift_round.id,
                credit_earned=True,
                commit=False,
            )
            claim.claim_status = ClaimStatus.REFUNDED.value
            claim.released_at = current_now
            refunded_total = (refunded_total + claim_pts).quantize(TWO_PLACES)
            await self._round_repo.append_event(
                round_id=gift_round.id,
                event_type=RoundEventType.CLAIM_REFUNDED,
                event_data={
                    "claim_id": claim.id,
                    "user_id": claim.user_id,
                    "amount": format_points(claim_pts),
                },
                point_transaction_id=ref_res.transaction.id,
                idempotency_key=f"evt:claim_refunded:{claim.id}",
            )

        unclaimed = (
            Decimal(packet.total_points) - Decimal(packet.claimed_points)
        ).quantize(TWO_PLACES)
        if unclaimed > ZERO:
            sfr_res = await self._staff_fund_service.return_round_unclaimed(
                staff_id=gift_round.staff_id,
                amount=unclaimed,
                idempotency_key=f"round_unclaimed:{gift_round.id}",
                reference_id=gift_round.id,
                reason=f"礼包轮次 {gift_round.round_no} 超时未领取余额退回工作人员礼包资金账户",
                commit=False,
            )
            await self._round_repo.append_event(
                round_id=gift_round.id,
                event_type=RoundEventType.UNCLAIMED_BALANCE_RETURNED,
                event_data={
                    "staff_id": gift_round.staff_id,
                    "amount": format_points(unclaimed),
                },
                staff_fund_record_id=sfr_res.record.id,
                idempotency_key=f"evt:unclaimed_return:{gift_round.id}",
            )

        gift_round.round_status = RoundStatus.REFUNDED.value
        packet.status = PacketStatus.REFUNDED.value
        gift_round.ended_at = current_now
        await self._task_repo.cancel_pending_tasks(
            task_type=ScheduledTaskType.ROUND_EXPIRE,
            reference_id=gift_round.id,
        )
        await self._audit_repo.record(
            action_type="ROUND_TIMEOUT_REFUND",
            target_type="gift_round",
            target_id=gift_round.id,
            operator_id=None,
            after_data={
                "round_no": gift_round.round_no,
                "refunded_claims_count": len(frozen_claims),
                "refunded_claims_points": format_points(refunded_total),
                "unclaimed_returned_points": format_points(unclaimed),
            },
        )
        target_bot_id = packet.bot_id
        target_chat_id = packet.telegram_chat_id
        target_message_id = packet.telegram_message_id
        await self._session.commit()

        if self._publisher is not None and target_message_id is not None:
            timeout_text = (
                "⏰ 本轮礼包已结束\n\n"
                "本轮未产生最终最佳领取者。\n\n"
                "已冻结积分已退回领取用户可用余额。\n"
                "剩余未领取积分已退回工作人员礼包资金账户。\n\n"
                "本轮活动结束。"
            )
            try:
                await self._publisher.edit_group_packet_message(
                    bot_id=target_bot_id,
                    chat_id=target_chat_id,
                    message_id=target_message_id,
                    text=timeout_text,
                    reply_markup=build_packet_card_keyboard(packet.id, is_active=False),
                )
            except Exception as exc:
                logger.warning(
                    "round_timeout_message_edit_failed",
                    round_id=round_id,
                    error_type=type(exc).__name__,
                )

        return RoundExpireResponse(
            round_id=gift_round.id,
            round_status=RoundStatus.REFUNDED,
            next_round_status=NextRoundStatus.NOT_AVAILABLE,
            refunded_claims_count=len(frozen_claims),
            refunded_claims_points=refunded_total,
            unclaimed_returned_points=unclaimed,
            is_duplicate=False,
        )

    async def recover_round(
        self,
        round_id: int,
        *,
        now: datetime | None = None,
    ) -> RoundDetailResponse:
        """Idempotently recover rounds stranded in BEST_LOCKED, EXPIRED, or ROLLBACK."""
        gift_round = await self._round_repo.get_by_id(round_id)
        if gift_round is None:
            raise NotFoundError(f"Gift round {round_id} not found")
        if gift_round.round_status in {
            RoundStatus.BEST_LOCKED.value,
            RoundStatus.SUCCESS.value,
        }:
            return await self.settle_locked_round(round_id, now=now)
        if gift_round.round_status in {
            RoundStatus.EXPIRED.value,
            RoundStatus.ROLLBACK.value,
        }:
            await self.expire_round(round_id, now=now)
        return await self._get_detail(round_id)

    async def get_round(self, round_id: int) -> RoundDetailResponse:
        return await self._get_detail(round_id)

    async def get_round_by_packet_id(self, packet_id: int) -> RoundDetailResponse | None:
        gift_round = await self._round_repo.get_by_packet_id(packet_id)
        if gift_round is None:
            return None
        return await self._get_detail(gift_round.id)

    async def get_best_candidate(self, round_id: int) -> RoundBestCandidateResponse:
        gift_round = await self._round_repo.get_by_id(round_id)
        if gift_round is None:
            raise NotFoundError(f"Gift round {round_id} not found")
        best_row = await self._round_repo.get_best_claim_for_round(round_id)
        if best_row is None:
            return RoundBestCandidateResponse(
                round_id=gift_round.id,
                round_no=gift_round.round_no,
                round_status=RoundStatus(gift_round.round_status),
                candidate_state="NONE",
                display_text="暂无领取记录。",
            )
        best_claim, best_user = best_row
        pts = Decimal(best_claim.claim_points).quantize(TWO_PLACES)
        is_locked = gift_round.round_status in {
            RoundStatus.BEST_LOCKED.value,
            RoundStatus.SUCCESS.value,
            RoundStatus.COMPLETED.value,
        }
        return RoundBestCandidateResponse(
            round_id=gift_round.id,
            round_no=gift_round.round_no,
            round_status=RoundStatus(gift_round.round_status),
            candidate_state="BEST_LOCKED" if is_locked else "BEST_CANDIDATE",
            best_user_public_display=UserDisplayService.get_public_user_display(
                best_user.telegram_user_id,
                best_claim.first_name_snapshot,
            ),
            best_claim_points=pts,
            best_claim_id=best_claim.id,
            claimed_at=best_claim.claimed_at,
            display_text=UserDisplayService.get_best_user_display(
                best_user.telegram_user_id,
                best_claim.first_name_snapshot,
                pts,
                is_locked=is_locked,
            ),
        )

    async def list_events(
        self,
        round_id: int,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> RoundEventListResponse:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        if await self._round_repo.get_by_id(round_id) is None:
            raise NotFoundError(f"Gift round {round_id} not found")
        rows, total = await self._round_repo.list_events(
            round_id, page=page, page_size=page_size
        )
        return RoundEventListResponse(
            items=[RoundEventItem.model_validate(r) for r in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def list_rounds(
        self,
        *,
        group_id: int | None = None,
        round_status: RoundStatus | None = None,
        next_round_status: NextRoundStatus | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> RoundListResponse:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        rows, total = await self._round_repo.list_rounds(
            group_id=group_id,
            round_status=round_status,
            next_round_status=next_round_status,
            page=page,
            page_size=page_size,
        )
        items = [
            await self._build_round_detail(rnd, pkt, gname)
            for rnd, pkt, gname in rows
        ]
        return RoundListResponse(items=items, total=total, page=page, page_size=page_size)
