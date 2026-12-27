"""Domain service for unified Telegram user identity, freezing, stats, and read-only histories."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from app.core.logging import get_logger
from app.models.enums import (
    ActivityType,
    ClaimStatus,
    NextRoundStatus,
    PacketStatus,
    PacketType,
    RoundStatus,
    UserStatus,
)
from app.models.point import PointAccount
from app.models.user import User
from app.repositories.audit_repository import AuditRepository
from app.repositories.bot_repository import BotRepository
from app.repositories.user_repository import UserRepository
from app.schemas.user import (
    PointAccountSummary,
    UserClaimedPacketItem,
    UserDetailResponse,
    UserInvitationSummary,
    UserListResponse,
    UserPacketsResponse,
    UserRoundRecordItem,
    UserRoundsResponse,
    UserSentPacketItem,
    UserStatsResponse,
)
from app.services.user_display_service import UserDisplayService
from app.utils.decimal_utils import TWO_PLACES

logger = get_logger(__name__)


def build_point_account_summary(account: PointAccount) -> PointAccountSummary:
    """Build serialized 2-decimal point account summary including total_balance."""
    avail = Decimal(account.available_balance).quantize(TWO_PLACES)
    frozen = Decimal(account.frozen_balance).quantize(TWO_PLACES)
    earned = Decimal(account.total_earned).quantize(TWO_PLACES)
    spent = Decimal(account.total_spent).quantize(TWO_PLACES)
    return PointAccountSummary(
        available_balance=avail,
        frozen_balance=frozen,
        total_balance=(avail + frozen).quantize(TWO_PLACES),
        total_earned=earned,
        total_spent=spent,
        updated_at=account.updated_at,
    )


class UserService:
    """Manage unified Telegram user identities across all three Bot roles."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._user_repo = UserRepository(session)
        self._bot_repo = BotRepository(session)
        self._audit_repo = AuditRepository(session)

    async def _require_active_admin(self, operator_id: int) -> None:
        if not await self._bot_repo.is_active_admin_user_id(operator_id):
            raise PermissionDeniedError("Operator user is not an active platform administrator")

    async def _build_user_detail(
        self,
        user: User,
        account: PointAccount,
        *,
        include_invitation: bool = True,
    ) -> UserDetailResponse:
        invitation_summary: UserInvitationSummary | None = None
        if include_invitation:
            attr_row = await self._user_repo.get_invitation_attribution(user.id)
            if attr_row is not None:
                attr, link, group = attr_row
                invitation_summary = UserInvitationSummary(
                    group_id=group.id,
                    group_name=group.group_name,
                    staff_id=attr.staff_id,
                    bot_id=attr.bot_id,
                    invite_code=link.invite_code,
                    attributed_at=attr.attributed_at,
                )

        return UserDetailResponse(
            id=user.id,
            telegram_user_id=user.telegram_user_id,
            username=user.username,
            first_name=user.first_name,
            last_name=user.last_name,
            avatar_file_id=user.avatar_file_id,
            status=UserStatus(user.status),
            frozen_reason=user.frozen_reason,
            frozen_at=user.frozen_at,
            frozen_by=user.frozen_by,
            created_at=user.created_at,
            updated_at=user.updated_at,
            last_active_at=user.last_active_at,
            points=build_point_account_summary(account),
            invitation=invitation_summary,
        )

    async def identify_or_create_user(
        self,
        *,
        telegram_user_id: int,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        avatar_file_id: str | None = None,
        bot_id: int | None = None,
        group_id: int | None = None,
        activity_type: ActivityType | None = None,
        action_name: str | None = None,
        event_data: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> tuple[User, PointAccount, bool]:
        """Auto-identify/upsert a Telegram user with unified 0.00 PointAccount."""
        if telegram_user_id <= 0:
            raise ValidationError("telegram_user_id must be positive")
        user, account, created = await self._user_repo.upsert_from_telegram(
            telegram_user_id=telegram_user_id,
            username=username,
            first_name=first_name,
            last_name=last_name,
            avatar_file_id=avatar_file_id,
        )
        if activity_type is not None and action_name:
            await self._user_repo.record_activity(
                user_id=user.id,
                activity_type=activity_type,
                action_name=action_name,
                bot_id=bot_id,
                group_id=group_id,
                event_data=event_data,
            )
        if commit:
            await self._session.commit()
            await self._session.refresh(user)
            await self._session.refresh(account)
        return user, account, created

    async def identify_user_detail(
        self,
        *,
        telegram_user_id: int,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        avatar_file_id: str | None = None,
        bot_id: int | None = None,
        group_id: int | None = None,
        action_name: str | None = None,
    ) -> tuple[UserDetailResponse, bool]:
        activity_type = ActivityType.SERVICE_ACTIVE if action_name else None
        user, account, created = await self.identify_or_create_user(
            telegram_user_id=telegram_user_id,
            username=username,
            first_name=first_name,
            last_name=last_name,
            avatar_file_id=avatar_file_id,
            bot_id=bot_id,
            group_id=group_id,
            activity_type=activity_type,
            action_name=action_name,
        )
        detail = await self._build_user_detail(user, account, include_invitation=True)
        return detail, created

    async def get_user_detail(self, user_id: int) -> UserDetailResponse:
        row = await self._user_repo.get_with_account(user_id)
        if row is None:
            raise NotFoundError(f"User {user_id} not found")
        user, account = row
        return await self._build_user_detail(user, account, include_invitation=True)

    async def get_user_detail_by_telegram_id(
        self,
        telegram_user_id: int,
        *,
        auto_create_profile: dict[str, Any] | None = None,
    ) -> UserDetailResponse:
        user = await self._user_repo.get_by_telegram_user_id(telegram_user_id)
        if user is None:
            if auto_create_profile is None:
                raise NotFoundError(f"User with telegram_user_id {telegram_user_id} not found")
            detail, _ = await self.identify_user_detail(
                telegram_user_id=telegram_user_id,
                username=auto_create_profile.get("username"),
                first_name=auto_create_profile.get("first_name"),
                last_name=auto_create_profile.get("last_name"),
                avatar_file_id=auto_create_profile.get("avatar_file_id"),
            )
            return detail
        return await self.get_user_detail(user.id)

    async def search_users(
        self,
        *,
        query: str | None = None,
        status: UserStatus | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> UserListResponse:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        rows, total = await self._user_repo.search_users(
            query=query,
            status=status,
            page=page,
            page_size=page_size,
        )
        items = [
            await self._build_user_detail(user, account, include_invitation=False)
            for user, account in rows
        ]
        return UserListResponse(items=items, total=total, page=page, page_size=page_size)

    async def list_users(
        self,
        *,
        status: UserStatus | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> UserListResponse:
        return await self.search_users(query=None, status=status, page=page, page_size=page_size)

    async def get_user_statistics(self) -> UserStatsResponse:
        stats = await self._user_repo.get_user_statistics()
        return UserStatsResponse(**stats)

    async def freeze_user(
        self,
        *,
        user_id: int,
        operator_id: int,
        reason: str,
        source_info: dict[str, Any] | None = None,
    ) -> UserDetailResponse:
        await self._require_active_admin(operator_id)
        clean_reason = reason.strip()
        if not clean_reason:
            raise ValidationError("Freeze reason is required")

        user = await self._user_repo.get_by_id_for_update(user_id)
        if user is None:
            raise NotFoundError(f"User {user_id} not found")
        if user.status == UserStatus.FROZEN.value:
            raise ConflictError("User account is already frozen")
        if user.status == UserStatus.DISABLED.value:
            raise ConflictError("Disabled user account cannot be frozen")

        before_data = {
            "status": user.status,
            "frozen_reason": user.frozen_reason,
            "frozen_at": user.frozen_at.isoformat() if user.frozen_at else None,
            "frozen_by": user.frozen_by,
        }
        now = datetime.now(UTC)
        user.status = UserStatus.FROZEN.value
        user.frozen_reason = clean_reason
        user.frozen_at = now
        user.frozen_by = operator_id
        await self._session.flush()

        await self._audit_repo.record(
            action_type="USER_FREEZE",
            target_type="user",
            target_id=user.id,
            operator_id=operator_id,
            before_data=before_data,
            after_data={
                "status": user.status,
                "frozen_reason": user.frozen_reason,
                "frozen_at": now.isoformat(),
                "frozen_by": operator_id,
            },
            source_info=source_info,
        )
        await self._session.commit()
        logger.info("user_frozen", user_id=user.id, operator_id=operator_id)
        return await self.get_user_detail(user.id)

    async def unfreeze_user(
        self,
        *,
        user_id: int,
        operator_id: int,
        reason: str | None = None,
        source_info: dict[str, Any] | None = None,
    ) -> UserDetailResponse:
        await self._require_active_admin(operator_id)
        user = await self._user_repo.get_by_id_for_update(user_id)
        if user is None:
            raise NotFoundError(f"User {user_id} not found")
        if user.status != UserStatus.FROZEN.value:
            raise ConflictError("Only frozen user accounts can be unfrozen")

        before_data = {
            "status": user.status,
            "frozen_reason": user.frozen_reason,
            "frozen_at": user.frozen_at.isoformat() if user.frozen_at else None,
            "frozen_by": user.frozen_by,
        }
        user.status = UserStatus.ACTIVE.value
        user.frozen_reason = None
        user.frozen_at = None
        user.frozen_by = None
        await self._session.flush()

        await self._audit_repo.record(
            action_type="USER_UNFREEZE",
            target_type="user",
            target_id=user.id,
            operator_id=operator_id,
            before_data=before_data,
            after_data={
                "status": user.status,
                "reason": reason.strip() if reason else None,
            },
            source_info=source_info,
        )
        await self._session.commit()
        logger.info("user_unfrozen", user_id=user.id, operator_id=operator_id)
        return await self.get_user_detail(user.id)

    async def record_service_activity(
        self,
        user_id: int,
        action_name: str,
        *,
        bot_id: int | None = None,
        event_data: dict[str, Any] | None = None,
    ) -> None:
        await self._user_repo.record_activity(
            user_id=user_id,
            activity_type=ActivityType.SERVICE_ACTIVE,
            action_name=action_name,
            bot_id=bot_id,
            event_data=event_data,
        )
        await self._session.commit()

    async def list_user_packets(
        self,
        user_id: int,
        *,
        direction: str = "ALL",
        page: int = 1,
        page_size: int = 10,
    ) -> UserPacketsResponse:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        norm_dir = direction.upper().strip()
        if norm_dir not in {"ALL", "SENT", "CLAIMED"}:
            raise ValidationError("direction must be ALL, SENT, or CLAIMED")

        sent_items: list[UserSentPacketItem] = []
        sent_total = 0
        claimed_items: list[UserClaimedPacketItem] = []
        claimed_total = 0

        if norm_dir in {"ALL", "SENT"}:
            rows, sent_total = await self._user_repo.list_sent_packets(
                user_id,
                page=page,
                page_size=page_size,
            )
            for pkt, group_name in rows:
                total_pts = Decimal(pkt.total_points).quantize(TWO_PLACES)
                claimed_pts = Decimal(pkt.claimed_points).quantize(TWO_PLACES)
                sent_items.append(
                    UserSentPacketItem(
                        packet_id=pkt.id,
                        packet_no=pkt.packet_no,
                        group_id=pkt.group_id,
                        group_name=group_name,
                        packet_type=PacketType(pkt.packet_type),
                        total_points=total_pts,
                        claimed_points=claimed_pts,
                        remaining_points=(total_pts - claimed_pts).quantize(TWO_PLACES),
                        total_count=pkt.total_count,
                        claimed_count=pkt.claimed_count,
                        status=PacketStatus(pkt.status),
                        created_at=pkt.created_at,
                    )
                )

        if norm_dir in {"ALL", "CLAIMED"}:
            rows_claimed, claimed_total = await self._user_repo.list_claimed_packets(
                user_id,
                page=page,
                page_size=page_size,
            )
            for claim, pkt, group_name in rows_claimed:
                claimed_items.append(
                    UserClaimedPacketItem(
                        claim_id=claim.id,
                        packet_id=pkt.id,
                        packet_no=pkt.packet_no,
                        group_id=pkt.group_id,
                        group_name=group_name,
                        claim_points=Decimal(claim.claim_points).quantize(TWO_PLACES),
                        claim_status=ClaimStatus(claim.claim_status),
                        claimed_at=claim.claimed_at,
                        released_at=claim.released_at,
                    )
                )

        return UserPacketsResponse(
            direction=norm_dir,
            sent_items=sent_items,
            sent_total=sent_total,
            claimed_items=claimed_items,
            claimed_total=claimed_total,
            page=page,
            page_size=page_size,
        )

    async def list_user_rounds(
        self,
        user_id: int,
        *,
        page: int = 1,
        page_size: int = 10,
    ) -> UserRoundsResponse:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")

        rows, total = await self._user_repo.list_user_rounds(
            user_id,
            page=page,
            page_size=page_size,
        )
        items: list[UserRoundRecordItem] = []
        for claim, gift_round, group_name, best_tg_id, best_first_name_snapshot in rows:
            best_display: str | None = None
            best_points: Decimal | None = None
            if best_tg_id is not None and gift_round.best_claim_points is not None:
                best_points = Decimal(gift_round.best_claim_points).quantize(TWO_PLACES)
                is_locked = gift_round.round_status in {
                    RoundStatus.BEST_LOCKED.value,
                    RoundStatus.SUCCESS.value,
                    RoundStatus.COMPLETED.value,
                }
                best_display = UserDisplayService.get_best_user_display(
                    best_tg_id,
                    best_first_name_snapshot,
                    best_points,
                    is_locked=is_locked,
                )
            items.append(
                UserRoundRecordItem(
                    round_id=gift_round.id,
                    round_no=gift_round.round_no,
                    group_id=gift_round.group_id,
                    group_name=group_name,
                    claim_points=Decimal(claim.claim_points).quantize(TWO_PLACES),
                    round_status=RoundStatus(gift_round.round_status),
                    next_round_status=NextRoundStatus(gift_round.next_round_status),
                    best_user_display=best_display,
                    best_claim_points=best_points,
                    is_chain_success=gift_round.next_round_status == NextRoundStatus.CREATED.value,
                    next_round_id=gift_round.next_round_id,
                    claimed_at=claim.claimed_at,
                )
            )
        return UserRoundsResponse(items=items, total=total, page=page, page_size=page_size)
