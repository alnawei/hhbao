"""Domain service for red packet creation (9-step check), scheduled pre-freeze, publish retry, cancel, and expiry."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import secrets
from typing import Any, Protocol

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AccountFrozenError,
    ConfigurationError,
    ConflictError,
    IdempotencyConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.logging import get_logger
from app.models.enums import (
    BotStatus,
    BotType,
    FundingSourceType,
    GroupPermissionCode,
    GroupRoleName,
    GroupStatus,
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
from app.models.user import User
from app.repositories.audit_repository import AuditRepository
from app.repositories.bot_repository import BotRepository
from app.repositories.group_repository import GroupRepository
from app.repositories.packet_repository import PacketRepository
from app.repositories.permission_repository import PermissionRepository
from app.repositories.round_repository import RoundRepository
from app.repositories.staff_fund_repository import StaffFundRepository
from app.repositories.task_repository import TaskRepository
from app.repositories.user_repository import UserRepository
from app.schemas.packet import (
    PacketCancelResponse,
    PacketDetailResponse,
    PacketExpireResponse,
    PacketListResponse,
)
from app.services.group_service import _serialize_config
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.staff_fund_service import StaffFundService
from app.services.user_display_service import UserDisplayService
from app.utils.decimal_utils import TWO_PLACES, ZERO, format_points, parse_decimal_amount
from app.utils.packet_split import validate_packet_share_bounds

logger = get_logger(__name__)

PUBLISH_RETRY_DELAYS_SECONDS: tuple[int, int, int] = (2, 5, 10)
MAX_PUBLISH_RETRIES = 3


class TelegramPacketPublisher(Protocol):
    """Abstract Telegram group message publisher injected by BotManager."""

    async def send_group_packet_message(
        self,
        *,
        bot_id: int,
        chat_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> int: ...

    async def edit_group_packet_message(
        self,
        *,
        bot_id: int,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> bool: ...


def _generate_packet_no() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return f"PKT{stamp}{secrets.token_hex(4).upper()}"


def _generate_round_no() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return f"RND{stamp}{secrets.token_hex(4).upper()}"


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _validate_idempotency_key(idempotency_key: str) -> str:
    clean = idempotency_key.strip()
    if not clean:
        raise ValidationError("idempotency_key is required")
    if len(clean) > 100:
        raise ValidationError("idempotency_key must be at most 100 characters")
    return clean


def build_packet_card_keyboard(
    packet_id: int,
    *,
    is_active: bool = True,
) -> InlineKeyboardMarkup:
    """Build inline keyboard attached to group red packet messages."""
    buttons: list[InlineKeyboardButton] = []
    if is_active:
        buttons.append(
            InlineKeyboardButton(text="立即领取", callback_data=f"grp:pkt:claim:{packet_id}")
        )
    buttons.append(
        InlineKeyboardButton(text="查看进度", callback_data=f"grp:pkt:progress:{packet_id}")
    )
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


def render_packet_card_text(
    packet: RedPacket,
    creator_public_display: str,
    expire_minutes: int,
) -> str:
    """Render public red packet message card using unified UserDisplayService formatting."""
    title = "🎁 福利积分红包" if packet.packet_type == PacketType.WELFARE.value else "🧧 积分红包"
    total_pts = Decimal(packet.total_points).quantize(TWO_PLACES)
    claimed_pts = Decimal(packet.claimed_points).quantize(TWO_PLACES)
    remaining = (total_pts - claimed_pts).quantize(TWO_PLACES)
    status_line = ""
    if packet.status == PacketStatus.COMPLETED.value:
        status_line = "\n状态：已领完"
    elif packet.status == PacketStatus.REFUNDED.value:
        status_line = "\n状态：已过期（未领取积分已退回原出资账户）"
    elif packet.status == PacketStatus.EXPIRED.value:
        status_line = "\n状态：已过期"
    return (
        f"{title}\n\n"
        f"编号：{packet.packet_no}\n"
        f"发布者：{creator_public_display}\n"
        f"总积分：{format_points(total_pts)}\n"
        f"红包份数：{packet.total_count}\n\n"
        f"已领取：{packet.claimed_count}/{packet.total_count}\n"
        f"剩余积分：{format_points(remaining)}\n\n"
        f"有效期：{expire_minutes} 分钟{status_line}"
    )


def build_packet_detail_response(
    packet: RedPacket,
    group_name: str,
    creator: User,
    *,
    is_duplicate: bool = False,
) -> PacketDetailResponse:
    total_pts = Decimal(packet.total_points).quantize(TWO_PLACES)
    claimed_pts = Decimal(packet.claimed_points).quantize(TWO_PLACES)
    creator_display = UserDisplayService.get_public_user_display(
        creator.telegram_user_id,
        creator.first_name,
    )
    return PacketDetailResponse(
        id=packet.id,
        packet_no=packet.packet_no,
        group_id=packet.group_id,
        group_name=group_name,
        bot_id=packet.bot_id,
        telegram_chat_id=packet.telegram_chat_id,
        telegram_message_id=packet.telegram_message_id,
        creator_user_id=packet.creator_user_id,
        creator_public_display=creator_display,
        packet_type=PacketType(packet.packet_type),
        funding_source_type=FundingSourceType(packet.funding_source_type),
        funding_source_id=packet.funding_source_id,
        total_points=total_pts,
        total_count=packet.total_count,
        claimed_points=claimed_pts,
        claimed_count=packet.claimed_count,
        remaining_points=(total_pts - claimed_pts).quantize(TWO_PLACES),
        status=PacketStatus(packet.status),
        config_snapshot=packet.config_snapshot,
        scheduled_at=packet.scheduled_at,
        retry_count=packet.retry_count,
        max_retries=packet.max_retries,
        failure_reason=packet.failure_reason,
        expires_at=packet.expires_at,
        created_at=packet.created_at,
        updated_at=packet.updated_at,
        is_duplicate=is_duplicate,
    )


class PacketService:
    """Manage red packet creation, publishing retries, cancellation, and expiration."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        publisher: TelegramPacketPublisher | None = None,
    ) -> None:
        self._session = session
        self._packet_repo = PacketRepository(session)
        self._group_repo = GroupRepository(session)
        self._bot_repo = BotRepository(session)
        self._user_repo = UserRepository(session)
        self._perm_repo = PermissionRepository(session)
        self._perm_service = PermissionService(session)
        self._point_service = PointService(session)
        self._staff_fund_repo = StaffFundRepository(session)
        self._staff_fund_service = StaffFundService(session)
        self._round_repo = RoundRepository(session)
        self._task_repo = TaskRepository(session)
        self._audit_repo = AuditRepository(session)
        self._publisher = publisher

    async def _get_detail_with_refresh(
        self, packet_id: int, *, is_duplicate: bool = False
    ) -> PacketDetailResponse:
        row = await self._packet_repo.get_detail_row(packet_id)
        if row is None:
            raise NotFoundError(f"Red packet {packet_id} not found")
        packet, group_name, creator = row
        await self._session.refresh(packet, attribute_names=["updated_at"])
        return build_packet_detail_response(
            packet, group_name, creator, is_duplicate=is_duplicate
        )

    async def _refund_original_account(
        self,
        *,
        packet: RedPacket,
        amount: Decimal,
        idempotency_key: str,
        is_scheduled_freeze: bool,
        reason: str,
    ) -> tuple[int | None, int | None]:
        if packet.funding_source_type == FundingSourceType.STAFF_FUND_ACCOUNT.value:
            if is_scheduled_freeze:
                sfr_res = await self._staff_fund_service.refund_scheduled_freeze(
                    fund_account_id=packet.funding_source_id,
                    amount=amount,
                    idempotency_key=idempotency_key,
                    reference_id=packet.id,
                    reason=reason,
                    commit=False,
                )
            else:
                sfr_res = await self._staff_fund_service.refund_packet(
                    fund_account_id=packet.funding_source_id,
                    amount=amount,
                    idempotency_key=idempotency_key,
                    reference_id=packet.id,
                    reason=reason,
                    commit=False,
                )
            return None, sfr_res.record.id

        if is_scheduled_freeze:
            pt_res = await self._point_service.release_frozen_points(
                user_id=packet.funding_source_id,
                amount=amount,
                transaction_type=PointTransactionType.SCHEDULED_PACKET_CANCEL_REFUND,
                idempotency_key=idempotency_key,
                reason=reason,
                reference_type="RED_PACKET",
                reference_id=packet.id,
                credit_earned=False,
                commit=False,
            )
        else:
            pt_res = await self._point_service.credit_available_points(
                user_id=packet.funding_source_id,
                amount=amount,
                transaction_type=PointTransactionType.PACKET_REFUND,
                idempotency_key=idempotency_key,
                reason=reason,
                reference_type="RED_PACKET",
                reference_id=packet.id,
                credit_earned=False,
                commit=False,
            )
        return pt_res.transaction.id, None

    async def create_packet(
        self,
        *,
        creator_user_id: int,
        group_id: int,
        packet_type: PacketType = PacketType.NORMAL,
        total_points: Decimal | str | int,
        total_count: int | None = None,
        expire_minutes: int | None = None,
        scheduled_at: datetime | None = None,
        idempotency_key: str,
        bot_id: int | None = None,
        auto_publish: bool = True,
        now: datetime | None = None,
        source_info: dict[str, Any] | None = None,
    ) -> PacketDetailResponse:
        """Create a normal or welfare red packet following the exact 9-step frozen check order."""
        current_now = _normalize_utc(now) if now is not None else datetime.now(UTC)
        clean_key = _validate_idempotency_key(idempotency_key)

        # Idempotent replay check before mutating state
        existing = await self._packet_repo.get_by_idempotency_key(clean_key)
        if existing is not None:
            parsed_check = parse_decimal_amount(total_points, field_name="total_points")
            if (
                existing.creator_user_id != creator_user_id
                or existing.group_id != group_id
                or existing.packet_type != packet_type.value
                or Decimal(existing.total_points).quantize(TWO_PLACES) != parsed_check
                or (total_count is not None and existing.total_count != total_count)
            ):
                raise IdempotencyConflictError(
                    "idempotency_key already used for a different red packet",
                    details={"idempotency_key": clean_key},
                )
            return await self._get_detail_with_refresh(existing.id, is_duplicate=True)

        # Step 1: Verify user identity
        creator = await self._user_repo.get_by_id(creator_user_id)
        if creator is None:
            raise NotFoundError(f"User {creator_user_id} not found")

        # Step 2: Verify group & Bot binding
        group = await self._group_repo.get_by_id(group_id)
        if group is None:
            raise NotFoundError(f"Group {group_id} not found")
        if group.status != GroupStatus.ACTIVE.value:
            raise ConflictError("Group is not active")
        if group.interaction_bot_id is None:
            raise PermissionDeniedError("Group is not bound to any interaction Bot")
        if bot_id is not None and group.interaction_bot_id != bot_id:
            raise PermissionDeniedError("Bot is not authorized for this Telegram group")
        bound_bot = await self._bot_repo.get_by_id(group.interaction_bot_id)
        if (
            bound_bot is None
            or bound_bot.status != BotStatus.ACTIVE.value
            or bound_bot.bot_type != BotType.GROUP_INTERACTION.value
        ):
            raise PermissionDeniedError("Bound group interaction Bot is not active")

        # Step 3: Check single-source permission via PermissionService (NEVER group_bot_configs)
        required_perm = (
            GroupPermissionCode.WELFARE_PACKET_CREATE
            if packet_type == PacketType.WELFARE
            else GroupPermissionCode.PACKET_CREATE
        )
        await self._perm_service.require_group_permission(
            group_id,
            creator_user_id,
            required_perm,
        )

        # Step 4: Check independent feature toggles in group_bot_configs
        config = await self._group_repo.get_config_by_group_id(group_id)
        if config is None:
            raise NotFoundError(f"Configuration for group {group_id} not found")
        if packet_type == PacketType.NORMAL and not config.enable_normal_packet:
            raise ConflictError("当前群组未开启普通红包功能")
        if packet_type == PacketType.WELFARE and not config.enable_welfare_packet:
            raise ConflictError("当前群组未开启福利红包功能")

        normalized_scheduled_at: datetime | None = None
        if scheduled_at is not None:
            if not config.enable_scheduled:
                raise ConflictError("当前群组未开启定时发布功能")
            normalized_scheduled_at = _normalize_utc(scheduled_at)
            if normalized_scheduled_at <= current_now:
                raise ValidationError("定时发布时间必须晚于当前时间")

        # Step 5: Check amount precision, range, and expiry range (1..1440 min)
        parsed_points = parse_decimal_amount(total_points, field_name="total_points")
        effective_role = await self._perm_repo.resolve_group_role(group_id, creator_user_id)
        if (
            effective_role == GroupRoleName.USER
            and parsed_points != parsed_points.to_integral_value()
        ):
            raise ValidationError("普通用户创建红包必须使用整数积分")
        min_amt = Decimal(config.min_packet_amount).quantize(TWO_PLACES)
        max_amt = Decimal(config.max_packet_amount).quantize(TWO_PLACES)
        if not (min_amt <= parsed_points <= max_amt):
            raise ValidationError(
                f"红包总积分必须在 {format_points(min_amt)} 至 {format_points(max_amt)} 之间",
                details={
                    "min_packet_amount": format_points(min_amt),
                    "max_packet_amount": format_points(max_amt),
                    "requested_points": format_points(parsed_points),
                },
            )
        resolved_expire = (
            expire_minutes if expire_minutes is not None else config.default_expire_minutes
        )
        if (
            not (1 <= resolved_expire <= 1440)
            or not (config.min_expire_minutes <= resolved_expire <= config.max_expire_minutes)
        ):
            raise ValidationError(
                f"红包有效期必须在 {config.min_expire_minutes} 至 {config.max_expire_minutes} 分钟之间（全局允许 1 至 1440 分钟）"
            )

        # Step 6: Check packet count and minimum share 0.01
        resolved_count = (
            total_count if total_count is not None else config.default_packet_count
        )
        if not (config.min_packet_count <= resolved_count <= config.max_packet_count):
            raise ValidationError(
                f"红包份数必须在 {config.min_packet_count} 至 {config.max_packet_count} 之间"
            )
        validate_packet_share_bounds(parsed_points, resolved_count)

        # Step 7: Check user account status
        if creator.status != UserStatus.ACTIVE.value:
            raise AccountFrozenError("账户当前处于冻结状态，无法创建红包。")

        # Step 8: Resolve funding source (and round staff if gift round is enabled)
        active_staff = None
        should_create_round = packet_type == PacketType.NORMAL and bool(config.enable_gift_round)
        round_staff_id: int | None = None
        if packet_type == PacketType.WELFARE:
            funding_source_type = FundingSourceType.ADMIN_ACCOUNT
            funding_source_id = creator_user_id
        else:
            active_staff = await self._staff_fund_repo.get_active_staff_by_user_id(
                creator_user_id
            )
            if active_staff is not None:
                fund_acct = await self._staff_fund_repo.ensure_fund_account(active_staff.id)
                funding_source_type = FundingSourceType.STAFF_FUND_ACCOUNT
                funding_source_id = fund_acct.id
            elif effective_role == GroupRoleName.ADMIN:
                funding_source_type = FundingSourceType.ADMIN_ACCOUNT
                funding_source_id = creator_user_id
            else:
                funding_source_type = FundingSourceType.USER_ACCOUNT
                funding_source_id = creator_user_id

        if should_create_round:
            round_staff_id = (
                active_staff.id
                if active_staff is not None
                else await self._round_repo.resolve_group_primary_staff_id(group.id)
            )
            if round_staff_id is None:
                raise ConflictError(
                    "开启礼包接龙的群组必须先配置至少一名有效工作人员以承接未领取余额退回。"
                )
            await self._staff_fund_repo.ensure_fund_account(round_staff_id)

        # Step 9: Atomically create RedPacket + config_snapshot + debit/pre-freeze + optional GiftRound + task + audit
        is_scheduled = normalized_scheduled_at is not None
        initial_status = PacketStatus.SCHEDULED if is_scheduled else PacketStatus.PENDING_PUBLISH
        base_time = normalized_scheduled_at if normalized_scheduled_at is not None else current_now
        expires_at = base_time + timedelta(minutes=resolved_expire)
        snapshot = {**_serialize_config(config), "expire_minutes": resolved_expire}

        try:
            packet = await self._packet_repo.create_packet(
                packet_no=_generate_packet_no(),
                idempotency_key=clean_key,
                group_id=group.id,
                bot_id=bound_bot.id,
                telegram_chat_id=group.telegram_chat_id,
                creator_user_id=creator_user_id,
                packet_type=packet_type.value,
                funding_source_type=funding_source_type.value,
                funding_source_id=funding_source_id,
                total_points=parsed_points,
                total_count=resolved_count,
                status=initial_status.value,
                config_snapshot=snapshot,
                scheduled_at=normalized_scheduled_at,
                max_retries=MAX_PUBLISH_RETRIES,
                expires_at=expires_at,
            )

            ledger_key = f"pkt_create:{clean_key}"
            funding_tx_id: int | None = None
            funding_sfr_id: int | None = None
            if funding_source_type == FundingSourceType.STAFF_FUND_ACCOUNT:
                assert active_staff is not None
                if is_scheduled:
                    sfr_res = await self._staff_fund_service.freeze_for_scheduled_packet(
                        staff_id=active_staff.id,
                        amount=parsed_points,
                        idempotency_key=ledger_key,
                        reference_id=packet.id,
                        reason=f"定时红包 {packet.packet_no} 预冻结资金",
                        commit=False,
                    )
                else:
                    sfr_res = await self._staff_fund_service.debit_for_packet_create(
                        staff_id=active_staff.id,
                        amount=parsed_points,
                        idempotency_key=ledger_key,
                        reference_id=packet.id,
                        reason=f"创建红包 {packet.packet_no}",
                        commit=False,
                    )
                funding_sfr_id = sfr_res.record.id
            else:
                if is_scheduled:
                    pt_res = await self._point_service.freeze_available_points(
                        user_id=creator_user_id,
                        amount=parsed_points,
                        transaction_type=PointTransactionType.SCHEDULED_PACKET_FREEZE,
                        idempotency_key=ledger_key,
                        reason=f"定时红包 {packet.packet_no} 预冻结资金",
                        reference_type="RED_PACKET",
                        reference_id=packet.id,
                        commit=False,
                    )
                else:
                    pt_res = await self._point_service.debit_available_points(
                        user_id=creator_user_id,
                        amount=parsed_points,
                        transaction_type=PointTransactionType.PACKET_CREATE,
                        idempotency_key=ledger_key,
                        reason=f"创建红包 {packet.packet_no}",
                        reference_type="RED_PACKET",
                        reference_id=packet.id,
                        commit=False,
                    )
                funding_tx_id = pt_res.transaction.id

            if should_create_round:
                assert round_staff_id is not None
                gift_round = await self._round_repo.create_round(
                    round_no=_generate_round_no(),
                    packet_id=packet.id,
                    group_id=group.id,
                    staff_id=round_staff_id,
                    funding_source_type=funding_source_type.value,
                    funding_source_id=funding_source_id,
                    total_amount=parsed_points,
                    expires_at=expires_at,
                    parent_round_id=None,
                    round_status=RoundStatus.PENDING,
                    next_round_status=NextRoundStatus.NOT_AVAILABLE,
                )
                await self._round_repo.append_event(
                    round_id=gift_round.id,
                    event_type=RoundEventType.ROUND_CREATED,
                    event_data={
                        "round_no": gift_round.round_no,
                        "packet_id": packet.id,
                        "packet_no": packet.packet_no,
                        "total_amount": format_points(parsed_points),
                        "funding_source_type": funding_source_type.value,
                        "funding_source_id": funding_source_id,
                    },
                    idempotency_key=f"evt:round_created:{gift_round.id}",
                    point_transaction_id=funding_tx_id,
                    staff_fund_record_id=funding_sfr_id,
                )

            if is_scheduled and normalized_scheduled_at is not None:
                await self._task_repo.enqueue_task(
                    task_type=ScheduledTaskType.PACKET_SCHEDULED_PUBLISH,
                    reference_id=packet.id,
                    idempotency_key=f"task:pkt_sched_pub:{packet.id}",
                    scheduled_at=normalized_scheduled_at,
                    payload={"packet_no": packet.packet_no},
                    max_retries=MAX_PUBLISH_RETRIES,
                )

            await self._audit_repo.record(
                action_type="PACKET_CREATE",
                target_type="red_packet",
                target_id=packet.id,
                operator_id=creator_user_id,
                after_data={
                    "packet_no": packet.packet_no,
                    "group_id": group.id,
                    "packet_type": packet_type.value,
                    "funding_source_type": funding_source_type.value,
                    "funding_source_id": funding_source_id,
                    "total_points": format_points(parsed_points),
                    "total_count": resolved_count,
                    "expire_minutes": resolved_expire,
                    "scheduled_at": normalized_scheduled_at.isoformat()
                    if normalized_scheduled_at
                    else None,
                    "status": initial_status.value,
                    "enable_gift_round": should_create_round,
                },
                source_info=source_info,
            )
            await self._session.commit()
            packet_id = packet.id
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate packet idempotency_key") from exc
        except Exception:
            await self._session.rollback()
            raise

        if not is_scheduled and auto_publish and self._publisher is not None:
            return await self.publish_packet(packet_id, now=current_now)
        return await self._get_detail_with_refresh(packet_id)

    async def publish_packet(
        self,
        packet_id: int,
        *,
        now: datetime | None = None,
    ) -> PacketDetailResponse:
        """Publish packet message to group; retry up to 3 times (2s/5s/10s) then refund."""
        if self._publisher is None:
            raise ConfigurationError("Telegram packet publisher is not configured")
        publish_now = _normalize_utc(now) if now is not None else datetime.now(UTC)

        # Phase A: lock GiftRound (if any) -> RedPacket, check idempotent terminal state, mark PUBLISHING
        gift_round = await self._round_repo.get_by_packet_id_for_update(packet_id)
        packet = await self._packet_repo.get_by_id_for_update(packet_id)
        if packet is None:
            raise NotFoundError(f"Red packet {packet_id} not found")
        if packet.status in {
            PacketStatus.ACTIVE.value,
            PacketStatus.COMPLETED.value,
            PacketStatus.EXPIRED.value,
            PacketStatus.REFUNDED.value,
            PacketStatus.CANCELLED.value,
            PacketStatus.PUBLISH_FAILED.value,
        }:
            return await self._get_detail_with_refresh(packet.id)

        creator = await self._user_repo.get_by_id(packet.creator_user_id)
        creator_display = (
            UserDisplayService.get_public_user_display(
                creator.telegram_user_id, creator.first_name
            )
            if creator is not None
            else UserDisplayService.get_public_user_display(None, None)
        )
        expire_minutes = int(packet.config_snapshot.get("expire_minutes", 10))
        card_text = render_packet_card_text(packet, creator_display, expire_minutes)
        if gift_round is not None:
            from app.services.round_service import build_round_progress_keyboard

            card_markup = build_round_progress_keyboard(
                packet.id, gift_round.id, is_active=True
            )
        else:
            card_markup = build_packet_card_keyboard(packet.id, is_active=True)
        target_bot_id = packet.bot_id
        target_chat_id = packet.telegram_chat_id

        packet.status = PacketStatus.PUBLISHING.value
        await self._session.commit()

        # Phase B: external Telegram send outside DB lock
        send_error: Exception | None = None
        message_id: int | None = None
        try:
            message_id = await self._publisher.send_group_packet_message(
                bot_id=target_bot_id,
                chat_id=target_chat_id,
                text=card_text,
                reply_markup=card_markup,
            )
        except Exception as exc:
            send_error = exc

        # Phase C: re-lock GiftRound (if any) -> RedPacket and apply outcome atomically
        gift_round = await self._round_repo.get_by_packet_id_for_update(packet_id)
        packet = await self._packet_repo.get_by_id_for_update(packet_id)
        assert packet is not None
        if packet.status in {
            PacketStatus.ACTIVE.value,
            PacketStatus.COMPLETED.value,
            PacketStatus.EXPIRED.value,
            PacketStatus.REFUNDED.value,
            PacketStatus.CANCELLED.value,
            PacketStatus.PUBLISH_FAILED.value,
        }:
            return await self._get_detail_with_refresh(packet.id)

        if send_error is None and message_id is not None:
            if packet.scheduled_at is not None:
                consume_key = f"pkt_sched_pub_consume:{packet.id}"
                if packet.funding_source_type == FundingSourceType.STAFF_FUND_ACCOUNT.value:
                    await self._staff_fund_service.consume_scheduled_freeze(
                        fund_account_id=packet.funding_source_id,
                        amount=Decimal(packet.total_points),
                        idempotency_key=consume_key,
                        reference_id=packet.id,
                        reason=f"定时红包 {packet.packet_no} 发布扣减预冻结资金",
                        commit=False,
                    )
                else:
                    await self._point_service.consume_frozen_points(
                        user_id=packet.funding_source_id,
                        amount=Decimal(packet.total_points),
                        transaction_type=PointTransactionType.SCHEDULED_PACKET_PUBLISH,
                        idempotency_key=consume_key,
                        reason=f"定时红包 {packet.packet_no} 发布扣减预冻结资金",
                        reference_type="RED_PACKET",
                        reference_id=packet.id,
                        commit=False,
                    )
                packet.expires_at = publish_now + timedelta(minutes=expire_minutes)

            packet.telegram_message_id = message_id
            packet.status = PacketStatus.ACTIVE.value
            packet.failure_reason = None
            if gift_round is not None:
                gift_round.round_status = RoundStatus.ACTIVE.value
                gift_round.started_at = publish_now
                gift_round.expires_at = packet.expires_at
                await self._round_repo.append_event(
                    round_id=gift_round.id,
                    event_type=RoundEventType.ROUND_STARTED,
                    event_data={
                        "round_no": gift_round.round_no,
                        "packet_id": packet.id,
                        "telegram_message_id": message_id,
                        "expires_at": packet.expires_at.isoformat(),
                    },
                    idempotency_key=f"evt:round_started:{gift_round.id}",
                )
                await self._task_repo.enqueue_task(
                    task_type=ScheduledTaskType.ROUND_EXPIRE,
                    reference_id=gift_round.id,
                    idempotency_key=f"task:round_expire:{gift_round.id}",
                    scheduled_at=packet.expires_at,
                    payload={"round_no": gift_round.round_no, "packet_id": packet.id},
                )
                if gift_round.parent_round_id is not None:
                    parent_round = await self._round_repo.get_by_id_for_update(
                        gift_round.parent_round_id
                    )
                    if parent_round is not None:
                        parent_round.next_round_id = gift_round.id
                        parent_round.next_round_status = NextRoundStatus.CREATED.value
                        parent_round.round_status = RoundStatus.COMPLETED.value
                        parent_round.ended_at = publish_now
                        await self._round_repo.append_event(
                            round_id=parent_round.id,
                            event_type=RoundEventType.NEXT_ROUND_CREATED,
                            event_data={
                                "next_round_id": gift_round.id,
                                "next_round_no": gift_round.round_no,
                                "packet_id": packet.id,
                            },
                            idempotency_key=f"evt:next_created:{parent_round.id}",
                        )
                        await self._round_repo.append_event(
                            round_id=parent_round.id,
                            event_type=RoundEventType.ROUND_COMPLETED,
                            event_data={
                                "round_no": parent_round.round_no,
                                "next_round_status": NextRoundStatus.CREATED.value,
                                "next_round_id": gift_round.id,
                            },
                            idempotency_key=f"evt:round_completed:{parent_round.id}",
                        )
            else:
                await self._task_repo.enqueue_task(
                    task_type=ScheduledTaskType.PACKET_EXPIRE,
                    reference_id=packet.id,
                    idempotency_key=f"task:pkt_expire:{packet.id}",
                    scheduled_at=packet.expires_at,
                    payload={"packet_no": packet.packet_no},
                )
            await self._session.commit()
            return await self._get_detail_with_refresh(packet.id)

        # Publish failed -> schedule retry (2s, 5s, 10s) or refund on exhaustion
        error_text = f"{type(send_error).__name__}: {send_error}"
        packet.failure_reason = error_text
        if packet.retry_count < packet.max_retries:
            delay_seconds = PUBLISH_RETRY_DELAYS_SECONDS[
                min(packet.retry_count, len(PUBLISH_RETRY_DELAYS_SECONDS) - 1)
            ]
            packet.retry_count += 1
            packet.status = PacketStatus.PUBLISHING.value
            retry_at = publish_now + timedelta(seconds=delay_seconds)
            await self._task_repo.enqueue_task(
                task_type=ScheduledTaskType.PACKET_PUBLISH_RETRY,
                reference_id=packet.id,
                idempotency_key=f"task:pkt_retry:{packet.id}:{packet.retry_count}",
                scheduled_at=retry_at,
                payload={"attempt": packet.retry_count, "delay_seconds": delay_seconds},
                max_retries=packet.max_retries,
            )
            await self._session.commit()
            logger.warning(
                "packet_publish_retry_scheduled",
                packet_id=packet.id,
                retry_count=packet.retry_count,
                delay_seconds=delay_seconds,
            )
            return await self._get_detail_with_refresh(packet.id)

        refund_amount = Decimal(packet.total_points).quantize(TWO_PLACES)
        refund_tx_id, refund_sfr_id = await self._refund_original_account(
            packet=packet,
            amount=refund_amount,
            idempotency_key=f"pkt_pub_fail_refund:{packet.id}",
            is_scheduled_freeze=packet.scheduled_at is not None,
            reason=f"红包 {packet.packet_no} 发布失败（重试耗尽）全额退款",
        )
        packet.status = PacketStatus.PUBLISH_FAILED.value
        if gift_round is not None:
            gift_round.round_status = RoundStatus.REFUNDED.value
            gift_round.ended_at = publish_now
            if gift_round.parent_round_id is not None:
                parent_round = await self._round_repo.get_by_id_for_update(
                    gift_round.parent_round_id
                )
                if parent_round is not None:
                    parent_round.next_round_id = None
                    parent_round.next_round_status = NextRoundStatus.FAILED.value
                    parent_round.round_status = RoundStatus.COMPLETED.value
                    parent_round.ended_at = publish_now
                    await self._round_repo.append_event(
                        round_id=parent_round.id,
                        event_type=RoundEventType.NEXT_ROUND_FAILED,
                        event_data={
                            "failed_child_round_id": gift_round.id,
                            "failed_packet_id": packet.id,
                            "reason": error_text,
                            "refunded_points": format_points(refund_amount),
                        },
                        idempotency_key=f"evt:next_failed:{parent_round.id}",
                        point_transaction_id=refund_tx_id,
                        staff_fund_record_id=refund_sfr_id,
                    )
                    await self._round_repo.append_event(
                        round_id=parent_round.id,
                        event_type=RoundEventType.ROUND_COMPLETED,
                        event_data={
                            "round_no": parent_round.round_no,
                            "next_round_status": NextRoundStatus.FAILED.value,
                            "reason": "next_round_publish_failed",
                        },
                        idempotency_key=f"evt:round_completed:{parent_round.id}",
                    )
        await self._audit_repo.record(
            action_type="PACKET_PUBLISH_FAILED_REFUND",
            target_type="red_packet",
            target_id=packet.id,
            operator_id=None,
            after_data={
                "packet_no": packet.packet_no,
                "retry_count": packet.retry_count,
                "failure_reason": error_text,
                "refunded_points": format_points(refund_amount),
                "funding_source_type": packet.funding_source_type,
                "funding_source_id": packet.funding_source_id,
            },
        )
        await self._session.commit()
        logger.warning(
            "packet_publish_exhausted_refunded",
            packet_id=packet.id,
            refunded_points=format_points(refund_amount),
        )
        return await self._get_detail_with_refresh(packet.id)

    async def cancel_scheduled_packet(
        self,
        *,
        packet_id: int,
        actor_user_id: int,
        reason: str | None = None,
        source_info: dict[str, Any] | None = None,
    ) -> PacketCancelResponse:
        """Cancel a scheduled packet before publish and unfreeze funds back to original account."""
        gift_round = await self._round_repo.get_by_packet_id_for_update(packet_id)
        packet = await self._packet_repo.get_by_id_for_update(packet_id)
        if packet is None:
            raise NotFoundError(f"Red packet {packet_id} not found")
        if packet.status == PacketStatus.CANCELLED.value:
            return PacketCancelResponse(
                packet_id=packet.id,
                status=PacketStatus.CANCELLED,
                refunded_points=ZERO,
                is_duplicate=True,
            )

        if actor_user_id != packet.creator_user_id:
            await self._perm_service.require_group_permission(
                packet.group_id,
                actor_user_id,
                GroupPermissionCode.PACKET_CANCEL,
            )

        if packet.status != PacketStatus.SCHEDULED.value:
            raise ConflictError("只有尚未发布的定时红包可以取消。")

        refund_amount = Decimal(packet.total_points).quantize(TWO_PLACES)
        clean_reason = (reason or "").strip() or f"取消定时红包 {packet.packet_no}"
        await self._refund_original_account(
            packet=packet,
            amount=refund_amount,
            idempotency_key=f"pkt_sched_cancel:{packet.id}",
            is_scheduled_freeze=True,
            reason=clean_reason,
        )
        await self._task_repo.cancel_pending_tasks(
            task_type=ScheduledTaskType.PACKET_SCHEDULED_PUBLISH,
            reference_id=packet.id,
        )
        packet.status = PacketStatus.CANCELLED.value
        if gift_round is not None:
            gift_round.round_status = RoundStatus.REFUNDED.value
            gift_round.ended_at = datetime.now(UTC)
        await self._audit_repo.record(
            action_type="PACKET_CANCEL",
            target_type="red_packet",
            target_id=packet.id,
            operator_id=actor_user_id,
            after_data={
                "packet_no": packet.packet_no,
                "status": packet.status,
                "refunded_points": format_points(refund_amount),
                "reason": clean_reason,
            },
            source_info=source_info,
        )
        await self._session.commit()
        return PacketCancelResponse(
            packet_id=packet.id,
            status=PacketStatus.CANCELLED,
            refunded_points=refund_amount,
            is_duplicate=False,
        )

    async def expire_packet(
        self,
        packet_id: int,
        *,
        now: datetime | None = None,
    ) -> PacketExpireResponse:
        """Expire an active non-round red packet and refund unclaimed points to original source."""
        current_now = _normalize_utc(now) if now is not None else datetime.now(UTC)
        packet = await self._packet_repo.get_by_id_for_update(packet_id)
        if packet is None:
            raise NotFoundError(f"Red packet {packet_id} not found")
        if packet.status in {
            PacketStatus.COMPLETED.value,
            PacketStatus.EXPIRED.value,
            PacketStatus.REFUNDED.value,
            PacketStatus.CANCELLED.value,
            PacketStatus.PUBLISH_FAILED.value,
        }:
            return PacketExpireResponse(
                packet_id=packet.id,
                status=PacketStatus(packet.status),
                refunded_points=ZERO,
                is_duplicate=True,
            )
        if packet.status not in {PacketStatus.ACTIVE.value, PacketStatus.SETTLING.value}:
            raise ConflictError("Only ACTIVE or SETTLING red packets can expire")
        if current_now < _normalize_utc(packet.expires_at):
            raise ValidationError("Red packet has not expired yet")
        if await self._packet_repo.has_gift_round(packet.id):
            raise ConflictError("Gift round packets are settled by RoundService")

        unclaimed = (Decimal(packet.total_points) - Decimal(packet.claimed_points)).quantize(
            TWO_PLACES
        )
        if unclaimed > ZERO:
            await self._refund_original_account(
                packet=packet,
                amount=unclaimed,
                idempotency_key=f"pkt_expire_refund:{packet.id}",
                is_scheduled_freeze=False,
                reason=f"红包 {packet.packet_no} 到期未领取积分退回原出资账户",
            )
            packet.status = PacketStatus.REFUNDED.value
            await self._audit_repo.record(
                action_type="PACKET_EXPIRE_REFUND",
                target_type="red_packet",
                target_id=packet.id,
                operator_id=None,
                after_data={
                    "packet_no": packet.packet_no,
                    "status": packet.status,
                    "refunded_points": format_points(unclaimed),
                    "funding_source_type": packet.funding_source_type,
                    "funding_source_id": packet.funding_source_id,
                },
            )
        else:
            packet.status = PacketStatus.EXPIRED.value

        target_bot_id = packet.bot_id
        target_chat_id = packet.telegram_chat_id
        target_message_id = packet.telegram_message_id
        final_status = PacketStatus(packet.status)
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
        await self._session.commit()

        if self._publisher is not None and target_message_id is not None:
            try:
                await self._publisher.edit_group_packet_message(
                    bot_id=target_bot_id,
                    chat_id=target_chat_id,
                    message_id=target_message_id,
                    text=updated_text,
                    reply_markup=build_packet_card_keyboard(packet.id, is_active=False),
                )
            except Exception as exc:
                logger.warning(
                    "packet_expire_message_edit_failed",
                    packet_id=packet.id,
                    error_type=type(exc).__name__,
                )

        return PacketExpireResponse(
            packet_id=packet.id,
            status=final_status,
            refunded_points=unclaimed,
            is_duplicate=False,
        )

    async def get_packet(self, packet_id: int) -> PacketDetailResponse:
        return await self._get_detail_with_refresh(packet_id)

    async def list_packets(
        self,
        *,
        group_id: int | None = None,
        status: PacketStatus | None = None,
        packet_type: PacketType | None = None,
        active_only: bool = False,
        page: int = 1,
        page_size: int = 10,
    ) -> PacketListResponse:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        rows, total = await self._packet_repo.list_packets(
            group_id=group_id,
            status=status,
            packet_type=packet_type,
            active_only=active_only,
            page=page,
            page_size=page_size,
        )
        items = [
            build_packet_detail_response(packet, group_name, creator)
            for packet, group_name, creator in rows
        ]
        return PacketListResponse(items=items, total=total, page=page, page_size=page_size)
