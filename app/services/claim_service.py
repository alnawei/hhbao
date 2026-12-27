"""Atomic ClaimService for non-round normal and welfare red packets (direct credit, 1 claim/user)."""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AccountFrozenError,
    ConflictError,
    IdempotencyConflictError,
    InsufficientBalanceError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.logging import get_logger
from app.models.enums import (
    ActivityType,
    ClaimStatus,
    GroupStatus,
    PacketStatus,
    PacketType,
    PointTransactionType,
    ScheduledTaskType,
    UserStatus,
)
from app.repositories.group_repository import GroupRepository
from app.repositories.packet_repository import PacketRepository
from app.repositories.point_repository import PointRepository
from app.repositories.task_repository import TaskRepository
from app.repositories.user_repository import UserRepository
from app.schemas.packet import (
    PacketClaimListResponse,
    PacketClaimRecordItem,
    PacketClaimResponse,
)
from app.services.packet_service import (
    TelegramPacketPublisher,
    build_packet_card_keyboard,
    render_packet_card_text,
)
from app.services.point_service import PointService
from app.services.user_display_service import UserDisplayService
from app.utils.decimal_utils import TWO_PLACES, ZERO, format_points
from app.utils.packet_split import compute_next_random_share

logger = get_logger(__name__)


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class ClaimService:
    """Handle concurrent red packet claims with deadlock-free RedPacket -> PointAccount locking."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        publisher: TelegramPacketPublisher | None = None,
        offer_notifier: object | None = None,
    ) -> None:
        self._session = session
        self._packet_repo = PacketRepository(session)
        self._group_repo = GroupRepository(session)
        self._user_repo = UserRepository(session)
        self._point_repo = PointRepository(session)
        self._point_service = PointService(session)
        self._task_repo = TaskRepository(session)
        self._publisher = publisher
        self._offer_notifier = offer_notifier

    async def claim_packet(
        self,
        *,
        packet_id: int,
        claimer_user_id: int,
        idempotency_key: str,
        bot_id: int | None = None,
        telegram_chat_id: int | None = None,
        now: datetime | None = None,
    ) -> PacketClaimResponse:
        """Atomically claim one share (direct credit to available_balance, no freeze)."""
        clean_key = idempotency_key.strip()
        if not clean_key:
            raise ValidationError("idempotency_key is required")
        if len(clean_key) > 100:
            raise ValidationError("idempotency_key must be at most 100 characters")
        current_now = _normalize_utc(now) if now is not None else datetime.now(UTC)

        # Verify user exists & is active
        claimer = await self._user_repo.get_by_id(claimer_user_id)
        if claimer is None:
            raise NotFoundError(f"User {claimer_user_id} not found")
        if claimer.status != UserStatus.ACTIVE.value:
            raise AccountFrozenError("账户当前处于冻结状态，无法参与活动。")

        # Gift round packets are handled by Phase 5 RoundService (lock ordering: GiftRound -> RedPacket -> PointAccount)
        if await self._packet_repo.has_gift_round(packet_id):
            from app.services.round_service import RoundService

            return await RoundService(
                self._session,
                publisher=self._publisher,
                offer_notifier=self._offer_notifier,  # type: ignore[arg-type]
            ).claim_round(
                packet_id=packet_id,
                claimer_user_id=claimer_user_id,
                idempotency_key=clean_key,
                bot_id=bot_id,
                telegram_chat_id=telegram_chat_id,
                now=current_now,
            )

        # Lock RedPacket FIRST for non-round packets (consistent lock ordering: RedPacket -> PointAccount)
        packet = await self._packet_repo.get_by_id_for_update(packet_id)
        if packet is None:
            raise NotFoundError(f"Red packet {packet_id} not found")

        group = await self._group_repo.get_by_id(packet.group_id)
        if group is None or group.status != GroupStatus.ACTIVE.value:
            raise PermissionDeniedError("群组未处于有效状态。")
        if bot_id is not None and group.interaction_bot_id != bot_id:
            raise PermissionDeniedError("当前群组未授权绑定此 Bot。")
        if telegram_chat_id is not None and group.telegram_chat_id != telegram_chat_id:
            raise PermissionDeniedError("请求群组与红包所属群组不匹配。")

        # Replay idempotency check BEFORE status/duplicate checks
        existing_by_key = await self._packet_repo.get_claim_by_idempotency_key(clean_key)
        if existing_by_key is not None:
            if (
                existing_by_key.packet_id != packet_id
                or existing_by_key.user_id != claimer_user_id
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
            packet.status != PacketStatus.ACTIVE.value
            or current_now >= _normalize_utc(packet.expires_at)
            or packet.claimed_count >= packet.total_count
        ):
            raise ConflictError("本轮礼包已经结束。")

        existing_user_claim = await self._packet_repo.get_claim_by_packet_and_user(
            packet.id, claimer.id
        )
        if existing_user_claim is not None:
            raise ConflictError("你已经领取过本轮礼包。")

        # Lock claimer PointAccount SECOND
        account = await self._point_repo.get_account_for_update(claimer.id)

        # Participation threshold check (immutable snapshot; welfare exempts; 0 exempts; >0 strict >)
        if packet.packet_type == PacketType.NORMAL.value:
            threshold = Decimal(
                str(packet.config_snapshot.get("participation_balance_threshold", "0.00"))
            ).quantize(TWO_PLACES)
            available = Decimal(account.available_balance).quantize(TWO_PLACES)
            if threshold > ZERO and available <= threshold:
                raise InsufficientBalanceError(
                    "可用积分不满足群组参与门槛。",
                    details={
                        "available_balance": format_points(available),
                        "threshold": format_points(threshold),
                    },
                )

        remaining_points = (
            Decimal(packet.total_points) - Decimal(packet.claimed_points)
        ).quantize(TWO_PLACES)
        remaining_count = packet.total_count - packet.claimed_count
        share = compute_next_random_share(remaining_points, remaining_count)
        first_name_snapshot = UserDisplayService.get_display_name(claimer.first_name)

        tx_type = (
            PointTransactionType.WELFARE_GRANT
            if packet.packet_type == PacketType.WELFARE.value
            else PointTransactionType.PACKET_CLAIM_DIRECT
        )
        try:
            await self._point_service.credit_available_points(
                user_id=claimer.id,
                amount=share,
                transaction_type=tx_type,
                idempotency_key=f"claim_credit:{clean_key}",
                reason=f"领取红包 {packet.packet_no}",
                reference_type="RED_PACKET",
                reference_id=packet.id,
                credit_earned=True,
                commit=False,
            )
            claim = await self._packet_repo.create_claim(
                packet_id=packet.id,
                user_id=claimer.id,
                first_name_snapshot=first_name_snapshot,
                claim_points=share,
                claim_status=ClaimStatus.RELEASED.value,
                idempotency_key=clean_key,
                claimed_at=current_now,
                released_at=current_now,
                round_id=None,
            )
            packet.claimed_count += 1
            packet.claimed_points = (Decimal(packet.claimed_points) + share).quantize(TWO_PLACES)
            if packet.claimed_count >= packet.total_count:
                packet.status = PacketStatus.COMPLETED.value
                await self._task_repo.cancel_pending_tasks(
                    task_type=ScheduledTaskType.PACKET_EXPIRE,
                    reference_id=packet.id,
                )
            await self._user_repo.record_activity(
                user_id=claimer.id,
                activity_type=ActivityType.INTERACTION_ACTIVE,
                action_name="packet_claim",
                bot_id=packet.bot_id,
                group_id=packet.group_id,
                event_data={
                    "packet_id": packet.id,
                    "packet_no": packet.packet_no,
                    "claim_points": format_points(share),
                },
            )
            creator = await self._user_repo.get_by_id(packet.creator_user_id)
            creator_display = (
                UserDisplayService.get_public_user_display(
                    creator.telegram_user_id, creator.first_name
                )
                if creator is not None
                else UserDisplayService.get_public_user_display(None, None)
            )
            expire_minutes = int(packet.config_snapshot.get("expire_minutes", 10))
            updated_text = render_packet_card_text(packet, creator_display, expire_minutes)
            is_still_active = packet.status == PacketStatus.ACTIVE.value
            target_bot_id = packet.bot_id
            target_chat_id = packet.telegram_chat_id
            target_message_id = packet.telegram_message_id
            new_remaining = (
                Decimal(packet.total_points) - Decimal(packet.claimed_points)
            ).quantize(TWO_PLACES)
            final_packet_status = PacketStatus(packet.status)
            final_claimed_count = packet.claimed_count
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("你已经领取过本轮礼包。") from exc
        except Exception:
            await self._session.rollback()
            raise

        # Best-effort message edit outside DB transaction
        if self._publisher is not None and target_message_id is not None:
            try:
                await self._publisher.edit_group_packet_message(
                    bot_id=target_bot_id,
                    chat_id=target_chat_id,
                    message_id=target_message_id,
                    text=updated_text,
                    reply_markup=build_packet_card_keyboard(
                        packet.id, is_active=is_still_active
                    ),
                )
            except Exception as exc:
                logger.warning(
                    "packet_claim_message_edit_failed",
                    packet_id=packet.id,
                    error_type=type(exc).__name__,
                )

        return PacketClaimResponse(
            claim_id=claim.id,
            packet_id=packet.id,
            packet_no=packet.packet_no,
            user_id=claimer.id,
            first_name_snapshot=first_name_snapshot,
            public_display=UserDisplayService.get_claim_display(
                claimer.telegram_user_id,
                first_name_snapshot,
                share,
            ),
            claim_points=share,
            claim_status=ClaimStatus.RELEASED,
            claimed_at=claim.claimed_at,
            released_at=claim.released_at,
            packet_status=final_packet_status,
            claimed_count=final_claimed_count,
            total_count=packet.total_count,
            remaining_points=new_remaining,
            is_duplicate=False,
        )

    async def list_packet_claims(
        self,
        packet_id: int,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> PacketClaimListResponse:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        packet = await self._packet_repo.get_by_id(packet_id)
        if packet is None:
            raise NotFoundError(f"Red packet {packet_id} not found")
        rows, total = await self._packet_repo.list_claims_for_packet(
            packet_id, page=page, page_size=page_size
        )
        items: list[PacketClaimRecordItem] = []
        for claim, user in rows:
            pts = Decimal(claim.claim_points).quantize(TWO_PLACES)
            pub_user = UserDisplayService.get_public_user_display(
                user.telegram_user_id,
                claim.first_name_snapshot,
            )
            display_text = UserDisplayService.get_claim_display(
                user.telegram_user_id,
                claim.first_name_snapshot,
                pts,
            )
            items.append(
                PacketClaimRecordItem(
                    claim_id=claim.id,
                    packet_id=claim.packet_id,
                    first_name_snapshot=claim.first_name_snapshot,
                    public_user_display=pub_user,
                    display_text=display_text,
                    claim_points=pts,
                    claim_status=ClaimStatus(claim.claim_status),
                    claimed_at=claim.claimed_at,
                    released_at=claim.released_at,
                )
            )
        return PacketClaimListResponse(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
        )
