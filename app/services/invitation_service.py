"""Domain service for per-staff Bot invitation links, visit logs, and immutable first-touch attribution."""

from datetime import UTC, date, datetime, time, timedelta
import secrets
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.models.enums import (
    BotStatus,
    BotType,
    GroupStatus,
    InviteLinkStatus,
    StaffStatus,
)
from app.repositories.audit_repository import AuditRepository
from app.repositories.bot_repository import BotRepository
from app.repositories.group_repository import GroupRepository
from app.repositories.invitation_repository import InvitationRepository
from app.repositories.staff_repository import StaffRepository
from app.repositories.user_repository import UserRepository
from app.schemas.invitation import (
    InvitationAttributionItem,
    InvitationAttributionListResponse,
    InvitationLinkListResponse,
    InvitationLinkResponse,
    InvitationStatItem,
    InvitationStatisticsResponse,
    InvitationVisitResponse,
)
from app.services.user_display_service import UserDisplayService


def generate_invite_code() -> str:
    """Generate a unique, Telegram deep-link-safe invitation code."""
    return f"inv_{secrets.token_hex(6)}"


def build_deep_link_url(bot_username: str, invite_code: str) -> str:
    """Build standard Telegram Bot start deep-link URL."""
    clean_username = bot_username.lstrip("@").strip()
    return f"https://t.me/{clean_username}?start={invite_code}"


def _normalize_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(UTC)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _date_bounds_utc(
    start_date: date | None, end_date: date | None
) -> tuple[datetime | None, datetime | None]:
    if start_date is not None and end_date is not None and end_date < start_date:
        raise ValidationError("end_date must be greater than or equal to start_date")
    start_dt = (
        datetime.combine(start_date, time.min, tzinfo=UTC)
        if start_date is not None
        else None
    )
    end_dt = (
        datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=UTC)
        if end_date is not None
        else None
    )
    return start_dt, end_dt


class InvitationService:
    """Manage independent invitation links and permanent first-touch user attributions."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._inv_repo = InvitationRepository(session)
        self._staff_repo = StaffRepository(session)
        self._bot_repo = BotRepository(session)
        self._group_repo = GroupRepository(session)
        self._user_repo = UserRepository(session)
        self._audit_repo = AuditRepository(session)

    async def _require_admin(self, operator_id: int) -> None:
        if not await self._bot_repo.is_active_admin_user_id(operator_id):
            raise PermissionDeniedError("Operator user is not an active platform administrator")

    async def _resolve_scope(
        self,
        *,
        actor_user_id: int,
        staff_id: int | None,
        group_id: int | None,
    ) -> tuple[bool, int | None, int | None]:
        is_admin = await self._bot_repo.is_active_admin_user_id(actor_user_id)
        if is_admin:
            return True, staff_id, group_id
        own_staff = await self._staff_repo.get_active_by_user_id(actor_user_id)
        if own_staff is None:
            raise PermissionDeniedError("无权访问邀请数据。")
        if staff_id is not None and staff_id != own_staff.id:
            raise PermissionDeniedError("无权访问其他工作人员的邀请数据。")
        if group_id is not None and not await self._staff_repo.is_staff_assigned_to_group(
            own_staff.id, group_id
        ):
            raise PermissionDeniedError("无权访问未授权群组的邀请数据。")
        return False, own_staff.id, group_id

    async def _build_link_response(self, link_id: int) -> InvitationLinkResponse:
        row = await self._inv_repo.get_link_detail_row(link_id)
        if row is None:
            raise NotFoundError(f"Invitation link {link_id} not found")
        link, staff, bot, group, visits, attrs = row
        return InvitationLinkResponse(
            id=link.id,
            staff_id=link.staff_id,
            staff_user_id=staff.user_id,
            bot_id=link.bot_id,
            bot_username=bot.bot_username,
            group_id=link.group_id,
            group_name=group.group_name,
            invite_code=link.invite_code,
            deep_link_url=build_deep_link_url(bot.bot_username, link.invite_code),
            status=InviteLinkStatus(link.status),
            visits_count=visits,
            attributions_count=attrs,
            created_at=link.created_at,
        )

    async def get_or_create_primary_link(
        self,
        *,
        staff_id: int,
        bot_id: int,
        group_id: int,
        actor_user_id: int,
        source_info: dict[str, Any] | None = None,
    ) -> InvitationLinkResponse:
        is_admin = await self._bot_repo.is_active_admin_user_id(actor_user_id)
        if not is_admin:
            own_staff = await self._staff_repo.get_active_by_user_id(actor_user_id)
            if own_staff is None or own_staff.id != staff_id:
                raise PermissionDeniedError("无权为其他工作人员创建邀请链接。")

        staff = await self._staff_repo.get_by_id(staff_id)
        if staff is None or staff.staff_status != StaffStatus.ACTIVE.value:
            raise ConflictError("目标工作人员不存在或已停用。")
        bot = await self._bot_repo.get_by_id(bot_id)
        if (
            bot is None
            or bot.status != BotStatus.ACTIVE.value
            or bot.bot_type != BotType.GROUP_INTERACTION.value
        ):
            raise ConflictError("目标群互动 Bot 不存在或未启用。")
        group = await self._group_repo.get_by_id(group_id)
        if (
            group is None
            or group.status != GroupStatus.ACTIVE.value
            or group.interaction_bot_id != bot_id
        ):
            raise ConflictError("目标群组未有效绑定该群互动 Bot。")
        assignment = await self._staff_repo.get_active_assignment(bot_id, staff_id)
        if assignment is None:
            raise PermissionDeniedError("该工作人员未分配至目标群互动 Bot，禁止生成邀请链接。")

        existing = await self._inv_repo.get_active_link_for_scope(staff_id, bot_id, group_id)
        if existing is not None:
            return await self._build_link_response(existing.id)

        try:
            link = await self._inv_repo.create_link(
                staff_id=staff_id,
                bot_id=bot_id,
                group_id=group_id,
                invite_code=generate_invite_code(),
            )
            await self._audit_repo.record(
                action_type="INVITATION_LINK_CREATE",
                target_type="invitation_link",
                target_id=link.id,
                operator_id=actor_user_id,
                after_data={
                    "staff_id": staff_id,
                    "bot_id": bot_id,
                    "group_id": group_id,
                    "invite_code": link.invite_code,
                },
                source_info=source_info,
            )
            await self._session.commit()
            link_id = link.id
        except IntegrityError:
            await self._session.rollback()
            existing = await self._inv_repo.get_active_link_for_scope(staff_id, bot_id, group_id)
            if existing is None:
                raise ConflictError("创建邀请链接冲突，请重试。")
            link_id = existing.id

        return await self._build_link_response(link_id)

    async def deactivate_link(
        self,
        *,
        link_id: int,
        operator_id: int,
        source_info: dict[str, Any] | None = None,
    ) -> InvitationLinkResponse:
        await self._require_admin(operator_id)
        link = await self._inv_repo.get_link_by_id(link_id)
        if link is None:
            raise NotFoundError(f"Invitation link {link_id} not found")
        if link.status != InviteLinkStatus.INACTIVE.value:
            before_status = link.status
            link.status = InviteLinkStatus.INACTIVE.value
            await self._audit_repo.record(
                action_type="INVITATION_LINK_DEACTIVATE",
                target_type="invitation_link",
                target_id=link.id,
                operator_id=operator_id,
                before_data={"status": before_status},
                after_data={"status": InviteLinkStatus.INACTIVE.value, "invite_code": link.invite_code},
                source_info=source_info,
            )
            await self._session.commit()
        return await self._build_link_response(link.id)

    async def record_visit(
        self,
        *,
        invite_code: str,
        telegram_user_id: int,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        bot_id: int | None = None,
        now: datetime | None = None,
    ) -> InvitationVisitResponse:
        """Record every visit and permanently attribute strictly brand-new non-self users once."""
        clean_code = invite_code.strip()
        if not clean_code:
            raise ValidationError("invite_code is required")
        if telegram_user_id <= 0:
            raise ValidationError("telegram_user_id must be positive")
        current_now = _normalize_utc(now)

        link = await self._inv_repo.get_link_by_code(clean_code)
        if link is None or link.status != InviteLinkStatus.ACTIVE.value:
            raise NotFoundError("邀请链接无效或已停用。")
        if bot_id is not None and link.bot_id != bot_id:
            raise PermissionDeniedError("邀请链接与当前 Bot 不匹配。")

        staff = await self._staff_repo.get_by_id(link.staff_id)
        if staff is None or staff.staff_status != StaffStatus.ACTIVE.value:
            raise ConflictError("邀请链接所属工作人员已停用。")
        bot = await self._bot_repo.get_by_id(link.bot_id)
        if bot is None or bot.status != BotStatus.ACTIVE.value:
            raise ConflictError("邀请链接所属 Bot 未启用。")
        group = await self._group_repo.get_by_id(link.group_id)
        if (
            group is None
            or group.status != GroupStatus.ACTIVE.value
            or group.interaction_bot_id != link.bot_id
        ):
            raise ConflictError("邀请链接所属群组已解绑或停用。")

        try:
            user, _, is_new_user = await self._user_repo.upsert_from_telegram(
                telegram_user_id=telegram_user_id,
                username=username,
                first_name=first_name,
                last_name=last_name,
            )
            visit = await self._inv_repo.create_visit(
                invite_link_id=link.id,
                staff_id=link.staff_id,
                bot_id=link.bot_id,
                group_id=link.group_id,
                visitor_telegram_user_id=telegram_user_id,
                visited_at=current_now,
            )

            attributed = False
            is_new_attribution = False
            attributed_staff_id: int | None = None
            attributed_group_id: int | None = None

            if is_new_user and user.id != staff.user_id:
                attr, inserted = await self._inv_repo.create_attribution_once(
                    user_id=user.id,
                    staff_id=link.staff_id,
                    bot_id=link.bot_id,
                    group_id=link.group_id,
                    source_invite_id=link.id,
                    attributed_at=current_now,
                )
                attributed = True
                is_new_attribution = inserted
                attributed_staff_id = attr.staff_id
                attributed_group_id = attr.group_id
                if inserted:
                    await self._audit_repo.record(
                        action_type="INVITATION_ATTRIBUTED",
                        target_type="invitation_attribution",
                        target_id=attr.id,
                        operator_id=None,
                        after_data={
                            "user_id": user.id,
                            "staff_id": attr.staff_id,
                            "bot_id": attr.bot_id,
                            "group_id": attr.group_id,
                            "source_invite_id": attr.source_invite_id,
                            "invite_code": link.invite_code,
                        },
                    )
            else:
                existing_attr = await self._inv_repo.get_attribution_by_user_id(user.id)
                if existing_attr is not None:
                    attributed = True
                    attributed_staff_id = existing_attr.staff_id
                    attributed_group_id = existing_attr.group_id

            await self._session.commit()
        except Exception:
            await self._session.rollback()
            raise

        return InvitationVisitResponse(
            visit_id=visit.id,
            invite_link_id=link.id,
            staff_id=link.staff_id,
            bot_id=link.bot_id,
            group_id=link.group_id,
            group_name=group.group_name,
            user_id=user.id,
            is_new_user=is_new_user,
            attributed=attributed,
            is_new_attribution=is_new_attribution,
            attributed_staff_id=attributed_staff_id,
            attributed_group_id=attributed_group_id,
            visited_at=visit.visited_at,
        )

    async def list_links(
        self,
        *,
        actor_user_id: int,
        staff_id: int | None = None,
        bot_id: int | None = None,
        group_id: int | None = None,
        status: InviteLinkStatus | None = None,
        ensure_for_staff: bool = False,
        page: int = 1,
        page_size: int = 20,
    ) -> InvitationLinkListResponse:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        _, scoped_staff_id, scoped_group_id = await self._resolve_scope(
            actor_user_id=actor_user_id,
            staff_id=staff_id,
            group_id=group_id,
        )
        if ensure_for_staff and scoped_staff_id is not None:
            auth_rows = await self._staff_repo.list_authorized_bot_groups_for_staff(
                scoped_staff_id
            )
            created_any = False
            for _, bot, grp in auth_rows:
                existing = await self._inv_repo.get_active_link_for_scope(
                    scoped_staff_id, bot.id, grp.id
                )
                if existing is None:
                    await self._inv_repo.create_link(
                        staff_id=scoped_staff_id,
                        bot_id=bot.id,
                        group_id=grp.id,
                        invite_code=generate_invite_code(),
                    )
                    created_any = True
            if created_any:
                await self._session.commit()

        rows, total = await self._inv_repo.list_links(
            staff_id=scoped_staff_id,
            bot_id=bot_id,
            group_id=scoped_group_id,
            status=status,
            page=page,
            page_size=page_size,
        )
        items = [
            InvitationLinkResponse(
                id=link.id,
                staff_id=link.staff_id,
                staff_user_id=staff.user_id,
                bot_id=link.bot_id,
                bot_username=bot.bot_username,
                group_id=link.group_id,
                group_name=group.group_name,
                invite_code=link.invite_code,
                deep_link_url=build_deep_link_url(bot.bot_username, link.invite_code),
                status=InviteLinkStatus(link.status),
                visits_count=visits,
                attributions_count=attrs,
                created_at=link.created_at,
            )
            for link, staff, bot, group, visits, attrs in rows
        ]
        return InvitationLinkListResponse(
            items=items, total=total, page=page, page_size=page_size
        )

    async def get_statistics(
        self,
        *,
        actor_user_id: int,
        staff_id: int | None = None,
        bot_id: int | None = None,
        group_id: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> InvitationStatisticsResponse:
        _, scoped_staff_id, scoped_group_id = await self._resolve_scope(
            actor_user_id=actor_user_id,
            staff_id=staff_id,
            group_id=group_id,
        )
        start_dt, end_dt = _date_bounds_utc(start_date, end_date)
        rows = await self._inv_repo.get_link_statistics(
            staff_id=scoped_staff_id,
            bot_id=bot_id,
            group_id=scoped_group_id,
            start_dt=start_dt,
            end_dt=end_dt,
        )
        items = [
            InvitationStatItem(
                invite_link_id=link.id,
                invite_code=link.invite_code,
                deep_link_url=build_deep_link_url(bot.bot_username, link.invite_code),
                staff_id=link.staff_id,
                bot_id=link.bot_id,
                bot_username=bot.bot_username,
                group_id=link.group_id,
                group_name=group.group_name,
                status=InviteLinkStatus(link.status),
                visits_count=visits,
                new_users_count=new_users,
            )
            for link, bot, group, visits, new_users in rows
        ]
        return InvitationStatisticsResponse(
            total_links=len(items),
            active_links=sum(1 for i in items if i.status == InviteLinkStatus.ACTIVE),
            total_visits=sum(i.visits_count for i in items),
            total_new_users=sum(i.new_users_count for i in items),
            start_date=start_date,
            end_date=end_date,
            items=items,
        )

    async def list_attributions(
        self,
        *,
        actor_user_id: int,
        staff_id: int | None = None,
        bot_id: int | None = None,
        group_id: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> InvitationAttributionListResponse:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        _, scoped_staff_id, scoped_group_id = await self._resolve_scope(
            actor_user_id=actor_user_id,
            staff_id=staff_id,
            group_id=group_id,
        )
        rows, total = await self._inv_repo.list_attributions(
            staff_id=scoped_staff_id,
            bot_id=bot_id,
            group_id=scoped_group_id,
            page=page,
            page_size=page_size,
        )
        items = [
            InvitationAttributionItem(
                id=attr.id,
                user_id=attr.user_id,
                user_public_display=UserDisplayService.get_public_user_display(
                    user.telegram_user_id,
                    user.first_name,
                ),
                staff_id=attr.staff_id,
                bot_id=attr.bot_id,
                group_id=attr.group_id,
                group_name=group.group_name,
                source_invite_id=attr.source_invite_id,
                invite_code=link.invite_code,
                attributed_at=attr.attributed_at,
            )
            for attr, user, group, link in rows
        ]
        return InvitationAttributionListResponse(
            items=items, total=total, page=page, page_size=page_size
        )
