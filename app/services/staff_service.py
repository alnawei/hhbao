"""Domain service for staff management, 1-primary/N-assistant limits, statistics, and manual reward reviews."""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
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
from app.models.bot import TelegramBot, TelegramGroup
from app.models.enums import (
    AssignmentRole,
    AssignmentStatus,
    BotStatus,
    BotType,
    GroupPermissionCode,
    GroupStatus,
    PermissionEffect,
    RewardReviewStatus,
    StaffStatus,
    UserStatus,
)
from app.models.staff import BotAssignment, StaffMember
from app.models.user import User
from app.repositories.audit_repository import AuditRepository
from app.repositories.bot_repository import BotRepository
from app.repositories.group_repository import GroupRepository
from app.repositories.invitation_repository import InvitationRepository
from app.repositories.permission_repository import PermissionRepository
from app.repositories.staff_fund_repository import StaffFundRepository
from app.repositories.staff_repository import MAX_ASSISTANTS_SETTING_KEY, StaffRepository
from app.repositories.user_repository import UserRepository
from app.schemas.staff import (
    BotAssignmentItem,
    BotStaffOverviewResponse,
    MaxAssistantsSettingResponse,
    StaffDetailResponse,
    StaffFundAccountSummary,
    StaffFundRecordListResponse,
    StaffGroupStatisticsItem,
    StaffListResponse,
    StaffRewardReviewListResponse,
    StaffRewardReviewResponse,
    StaffStatisticsResponse,
)
from app.services.staff_fund_service import StaffFundService
from app.services.user_display_service import UserDisplayService
from app.utils.decimal_utils import TWO_PLACES, ZERO, format_points, parse_decimal_amount


def _generate_invite_code() -> str:
    return f"inv_{secrets.token_hex(6)}"


def _to_fund_summary(account: Any) -> StaffFundAccountSummary:
    avail = Decimal(account.available_balance).quantize(TWO_PLACES)
    frozen = Decimal(account.frozen_balance).quantize(TWO_PLACES)
    return StaffFundAccountSummary(
        fund_account_id=account.id,
        staff_id=account.staff_id,
        available_balance=avail,
        frozen_balance=frozen,
        total_balance=(avail + frozen).quantize(TWO_PLACES),
        updated_at=account.updated_at,
    )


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


class StaffService:
    """Manage staff lifecycle, bot assignments, isolated stats, and manual reward reviews."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._staff_repo = StaffRepository(session)
        self._fund_repo = StaffFundRepository(session)
        self._fund_service = StaffFundService(session)
        self._inv_repo = InvitationRepository(session)
        self._bot_repo = BotRepository(session)
        self._group_repo = GroupRepository(session)
        self._user_repo = UserRepository(session)
        self._perm_repo = PermissionRepository(session)
        self._audit_repo = AuditRepository(session)

    async def _require_active_admin(self, operator_id: int) -> None:
        if not await self._bot_repo.is_active_admin_user_id(operator_id):
            raise PermissionDeniedError("Operator user is not an active platform administrator")

    async def _is_explicitly_denied_statistics(
        self, group_id: int, user_id: int
    ) -> bool:
        role = await self._perm_repo.resolve_group_role(group_id, user_id)
        user_effect, role_effect = await self._perm_repo.get_group_permission_effects(
            group_id=group_id,
            user_id=user_id,
            role_name=role.value,
            permission_code=GroupPermissionCode.STATISTICS_VIEW.value,
        )
        if user_effect == PermissionEffect.DENY:
            return True
        if user_effect is None and role_effect == PermissionEffect.DENY:
            return True
        return False

    async def _require_admin_or_own_staff(
        self, staff_id: int, actor_user_id: int
    ) -> tuple[bool, StaffMember]:
        staff = await self._staff_repo.get_by_id(staff_id)
        if staff is None:
            raise NotFoundError(f"Staff {staff_id} not found")
        if await self._bot_repo.is_active_admin_user_id(actor_user_id):
            return True, staff
        own_staff = await self._staff_repo.get_active_by_user_id(actor_user_id)
        if own_staff is None or own_staff.id != staff_id:
            raise PermissionDeniedError("无权访问其他工作人员的数据。")
        return False, staff

    async def _build_assignment_item(
        self,
        assignment: BotAssignment,
        bot: TelegramBot,
        group: TelegramGroup | None,
        staff: StaffMember,
        user: User,
    ) -> BotAssignmentItem:
        return BotAssignmentItem(
            assignment_id=assignment.id,
            bot_id=bot.id,
            bot_username=bot.bot_username,
            group_id=group.id if group is not None else None,
            group_name=group.group_name if group is not None else None,
            staff_id=staff.id,
            staff_user_id=user.id,
            staff_display_name=UserDisplayService.get_display_name(user.first_name),
            assignment_role=AssignmentRole(assignment.assignment_role),
            status=AssignmentStatus(assignment.status),
            created_at=assignment.created_at,
        )

    async def _build_staff_detail(
        self, staff: StaffMember, user: User
    ) -> StaffDetailResponse:
        fund_account = await self._fund_repo.ensure_fund_account(staff.id)
        await self._session.refresh(staff, attribute_names=["updated_at"])
        await self._session.refresh(fund_account, attribute_names=["updated_at"])
        assign_rows = await self._staff_repo.list_assignments_for_staff(
            staff.id, active_only=True
        )
        assignments = [
            await self._build_assignment_item(a, b, g, staff, user)
            for a, b, g in assign_rows
        ]
        return StaffDetailResponse(
            id=staff.id,
            user_id=user.id,
            telegram_user_id=user.telegram_user_id,
            username=user.username,
            first_name=user.first_name,
            staff_status=StaffStatus(staff.staff_status),
            fund_account=_to_fund_summary(fund_account),
            assignments=assignments,
            created_at=staff.created_at,
            updated_at=staff.updated_at,
        )

    async def resolve_active_staff_by_telegram_id(
        self, telegram_user_id: int
    ) -> StaffMember | None:
        return await self._staff_repo.get_active_by_telegram_user_id(telegram_user_id)

    async def resolve_active_staff_by_user_id(self, user_id: int) -> StaffMember | None:
        return await self._staff_repo.get_active_by_user_id(user_id)

    # -------------------- Staff Directory & Lifecycle -------------------- #
    async def add_staff(
        self,
        *,
        operator_id: int,
        user_id: int | None = None,
        telegram_user_id: int | None = None,
        source_info: dict[str, Any] | None = None,
    ) -> StaffDetailResponse:
        await self._require_active_admin(operator_id)
        if (user_id is None) == (telegram_user_id is None):
            raise ValidationError("Provide exactly one of user_id or telegram_user_id")

        user = (
            await self._user_repo.get_by_id(user_id)
            if user_id is not None
            else await self._user_repo.get_by_telegram_user_id(telegram_user_id or 0)
        )
        if user is None:
            raise NotFoundError("Target user not found")
        if user.status == UserStatus.DISABLED.value:
            raise ConflictError("已禁用用户无法设为工作人员。")

        existing = await self._staff_repo.get_by_user_id(user.id)
        if existing is not None:
            if existing.staff_status == StaffStatus.ACTIVE.value:
                raise ConflictError("该用户已是有效工作人员。")
            before_status = existing.staff_status
            existing.staff_status = StaffStatus.ACTIVE.value
            await self._fund_repo.ensure_fund_account(existing.id)
            await self._audit_repo.record(
                action_type="STAFF_CREATE",
                target_type="staff_member",
                target_id=existing.id,
                operator_id=operator_id,
                before_data={"staff_status": before_status},
                after_data={"user_id": user.id, "staff_status": StaffStatus.ACTIVE.value, "reactivated": True},
                source_info=source_info,
            )
            await self._session.commit()
            return await self._build_staff_detail(existing, user)

        staff = await self._staff_repo.create_staff(user.id)
        await self._fund_repo.ensure_fund_account(staff.id)
        await self._audit_repo.record(
            action_type="STAFF_CREATE",
            target_type="staff_member",
            target_id=staff.id,
            operator_id=operator_id,
            after_data={
                "user_id": user.id,
                "telegram_user_id": user.telegram_user_id,
                "staff_status": StaffStatus.ACTIVE.value,
            },
            source_info=source_info,
        )
        await self._session.commit()
        return await self._build_staff_detail(staff, user)

    async def update_staff_status(
        self,
        *,
        staff_id: int,
        staff_status: StaffStatus,
        operator_id: int,
        source_info: dict[str, Any] | None = None,
    ) -> StaffDetailResponse:
        await self._require_active_admin(operator_id)
        staff = await self._staff_repo.get_by_id_for_update(staff_id)
        if staff is None:
            raise NotFoundError(f"Staff {staff_id} not found")
        user = await self._user_repo.get_by_id(staff.user_id)
        assert user is not None

        before_status = staff.staff_status
        staff.staff_status = staff_status.value
        deactivated_assignments = 0
        deactivated_links = 0
        if staff_status == StaffStatus.INACTIVE:
            deactivated_assignments = await self._staff_repo.deactivate_assignments_for_staff(
                staff.id
            )
            deactivated_links = await self._inv_repo.deactivate_links_for_staff(staff.id)

        await self._audit_repo.record(
            action_type="STAFF_STATUS_UPDATE",
            target_type="staff_member",
            target_id=staff.id,
            operator_id=operator_id,
            before_data={"staff_status": before_status},
            after_data={
                "staff_status": staff_status.value,
                "deactivated_assignments": deactivated_assignments,
                "deactivated_links": deactivated_links,
            },
            source_info=source_info,
        )
        await self._session.commit()
        return await self._build_staff_detail(staff, user)

    async def get_staff_detail(
        self, staff_id: int, *, actor_user_id: int
    ) -> StaffDetailResponse:
        _, staff = await self._require_admin_or_own_staff(staff_id, actor_user_id)
        user = await self._user_repo.get_by_id(staff.user_id)
        assert user is not None
        detail = await self._build_staff_detail(staff, user)
        await self._session.commit()
        return detail

    async def list_staff(
        self,
        *,
        operator_id: int,
        status: StaffStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> StaffListResponse:
        await self._require_active_admin(operator_id)
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        rows, total = await self._staff_repo.list_staff(
            status=status, page=page, page_size=page_size
        )
        items = [await self._build_staff_detail(staff, user) for staff, user in rows]
        await self._session.commit()
        return StaffListResponse(items=items, total=total, page=page, page_size=page_size)

    # -------------------- System Settings (max_assistants_per_bot) -------------------- #
    async def get_max_assistants_setting(
        self, *, operator_id: int
    ) -> MaxAssistantsSettingResponse:
        await self._require_active_admin(operator_id)
        row = await self._staff_repo.get_max_assistants_setting()
        max_val = await self._staff_repo.get_max_assistants_per_bot()
        return MaxAssistantsSettingResponse(
            setting_key=MAX_ASSISTANTS_SETTING_KEY,
            max_assistants_per_bot=max_val,
            updated_by=row.updated_by if row is not None else None,
            updated_at=row.updated_at if row is not None else None,
        )

    async def update_max_assistants_setting(
        self,
        *,
        max_assistants_per_bot: int,
        operator_id: int,
        source_info: dict[str, Any] | None = None,
    ) -> MaxAssistantsSettingResponse:
        await self._require_active_admin(operator_id)
        if max_assistants_per_bot < 0 or max_assistants_per_bot > 50:
            raise ValidationError("max_assistants_per_bot must be between 0 and 50")
        before_val = await self._staff_repo.get_max_assistants_per_bot()
        row = await self._staff_repo.set_max_assistants_per_bot(
            max_assistants_per_bot, updated_by=operator_id
        )
        await self._audit_repo.record(
            action_type="SYSTEM_SETTING_UPDATE",
            target_type="system_setting",
            target_id=MAX_ASSISTANTS_SETTING_KEY,
            operator_id=operator_id,
            before_data={"value": before_val},
            after_data={"value": max_assistants_per_bot},
            source_info=source_info,
        )
        await self._session.commit()
        await self._session.refresh(row, attribute_names=["updated_at"])
        return MaxAssistantsSettingResponse(
            setting_key=MAX_ASSISTANTS_SETTING_KEY,
            max_assistants_per_bot=max_assistants_per_bot,
            updated_by=row.updated_by,
            updated_at=row.updated_at,
        )

    # -------------------- Bot Assignments (1 Primary + Max N Assistants) -------------------- #
    async def assign_bot_staff(
        self,
        *,
        bot_id: int,
        staff_id: int,
        assignment_role: AssignmentRole,
        operator_id: int,
        source_info: dict[str, Any] | None = None,
    ) -> BotAssignmentItem:
        await self._require_active_admin(operator_id)

        # Lock Bot row FIRST to serialize concurrent PRIMARY and ASSISTANT cap checks
        bot = await self._staff_repo.lock_bot_for_update(bot_id)
        if bot is None:
            raise NotFoundError(f"Bot {bot_id} not found")
        if bot.bot_type != BotType.GROUP_INTERACTION.value:
            raise ValidationError("只能为群互动 Bot（GROUP_INTERACTION）分配工作人员。")
        if bot.status != BotStatus.ACTIVE.value:
            raise ConflictError("目标群互动 Bot 未处于有效状态。")

        staff = await self._staff_repo.get_by_id(staff_id)
        if staff is None or staff.staff_status != StaffStatus.ACTIVE.value:
            raise ConflictError("目标工作人员不存在或已停用。")
        user = await self._user_repo.get_by_id(staff.user_id)
        if user is None or user.status != UserStatus.ACTIVE.value:
            raise ConflictError("工作人员关联的用户账户未处于有效状态。")

        existing_pair = await self._staff_repo.get_active_assignment(bot_id, staff_id)
        if existing_pair is not None:
            raise ConflictError("该工作人员已分配至当前群互动 Bot。")

        if assignment_role == AssignmentRole.PRIMARY:
            existing_primary = await self._staff_repo.get_active_primary(bot_id)
            if existing_primary is not None:
                raise ConflictError("每个群互动 Bot 只能有一名有效主要负责人（PRIMARY）。")
        else:
            max_assistants = await self._staff_repo.get_max_assistants_per_bot()
            current_assistants = await self._staff_repo.count_active_assistants(bot_id)
            if current_assistants >= max_assistants:
                raise ConflictError(
                    f"该群互动 Bot 的协助人员已达上限（最多 {max_assistants} 名）。",
                    details={
                        "current_assistants": current_assistants,
                        "max_assistants_per_bot": max_assistants,
                    },
                )

        try:
            assignment = await self._staff_repo.create_assignment(
                bot_id=bot_id, staff_id=staff_id, assignment_role=assignment_role
            )
            await self._fund_repo.ensure_fund_account(staff_id)

            bound_group = await self._group_repo.get_active_by_bot_id(bot_id)
            created_link_code: str | None = None
            if bound_group is not None:
                existing_link = await self._inv_repo.get_active_link_for_scope(
                    staff_id, bot_id, bound_group.id
                )
                if existing_link is None:
                    created_link_code = _generate_invite_code()
                    await self._inv_repo.create_link(
                        staff_id=staff_id,
                        bot_id=bot_id,
                        group_id=bound_group.id,
                        invite_code=created_link_code,
                    )

            await self._audit_repo.record(
                action_type="STAFF_ASSIGN",
                target_type="bot_assignment",
                target_id=assignment.id,
                operator_id=operator_id,
                after_data={
                    "bot_id": bot_id,
                    "staff_id": staff_id,
                    "assignment_role": assignment_role.value,
                    "group_id": bound_group.id if bound_group is not None else None,
                    "auto_invite_code": created_link_code,
                },
                source_info=source_info,
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("人员分配冲突，请刷新后重试。") from exc
        except Exception:
            await self._session.rollback()
            raise

        return await self._build_assignment_item(assignment, bot, bound_group, staff, user)

    async def remove_bot_staff(
        self,
        *,
        assignment_id: int,
        operator_id: int,
        source_info: dict[str, Any] | None = None,
    ) -> BotAssignmentItem:
        await self._require_active_admin(operator_id)
        assignment = await self._staff_repo.get_assignment_by_id(assignment_id)
        if assignment is None:
            raise NotFoundError(f"Bot assignment {assignment_id} not found")
        bot = await self._bot_repo.get_by_id(assignment.bot_id)
        staff = await self._staff_repo.get_by_id(assignment.staff_id)
        assert bot is not None and staff is not None
        user = await self._user_repo.get_by_id(staff.user_id)
        assert user is not None
        group = await self._group_repo.get_active_by_bot_id(bot.id)

        if assignment.status != AssignmentStatus.INACTIVE.value:
            before_status = assignment.status
            assignment.status = AssignmentStatus.INACTIVE.value
            await self._audit_repo.record(
                action_type="STAFF_UNASSIGN",
                target_type="bot_assignment",
                target_id=assignment.id,
                operator_id=operator_id,
                before_data={"status": before_status},
                after_data={
                    "bot_id": bot.id,
                    "staff_id": staff.id,
                    "assignment_role": assignment.assignment_role,
                    "status": AssignmentStatus.INACTIVE.value,
                },
                source_info=source_info,
            )
            await self._session.commit()

        return await self._build_assignment_item(assignment, bot, group, staff, user)

    async def get_bot_staff_overview(self, bot_id: int) -> BotStaffOverviewResponse:
        bot = await self._bot_repo.get_by_id(bot_id)
        if bot is None:
            raise NotFoundError(f"Bot {bot_id} not found")
        group = await self._group_repo.get_active_by_bot_id(bot_id)
        max_assistants = await self._staff_repo.get_max_assistants_per_bot()
        rows = await self._staff_repo.list_assignments_for_bot(bot_id, active_only=True)
        primary: BotAssignmentItem | None = None
        assistants: list[BotAssignmentItem] = []
        for assignment, staff, user in rows:
            item = await self._build_assignment_item(assignment, bot, group, staff, user)
            if item.assignment_role == AssignmentRole.PRIMARY:
                primary = item
            else:
                assistants.append(item)
        return BotStaffOverviewResponse(
            bot_id=bot.id,
            bot_username=bot.bot_username,
            group_id=group.id if group is not None else None,
            group_name=group.group_name if group is not None else None,
            max_assistants_per_bot=max_assistants,
            primary_staff=primary,
            assistants=assistants,
        )

    # -------------------- Gift Fund Queries -------------------- #
    async def get_staff_fund_summary(
        self, staff_id: int, *, actor_user_id: int
    ) -> StaffFundAccountSummary:
        await self._require_admin_or_own_staff(staff_id, actor_user_id)
        return await self._fund_service.get_account_summary(staff_id)

    async def list_staff_fund_records(
        self,
        staff_id: int,
        *,
        actor_user_id: int,
        record_type: Any = None,
        page: int = 1,
        page_size: int = 20,
    ) -> StaffFundRecordListResponse:
        await self._require_admin_or_own_staff(staff_id, actor_user_id)
        return await self._fund_service.list_records(
            staff_id,
            record_type=record_type,
            page=page,
            page_size=page_size,
        )

    # -------------------- Isolated Performance Statistics -------------------- #
    async def get_staff_statistics(
        self,
        *,
        staff_id: int,
        actor_user_id: int,
        group_id: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        sync_snapshot: bool = True,
    ) -> StaffStatisticsResponse:
        is_admin, staff = await self._require_admin_or_own_staff(staff_id, actor_user_id)
        start_dt, end_dt = _date_bounds_utc(start_date, end_date)
        authorized = await self._staff_repo.list_authorized_bot_groups_for_staff(staff_id)

        if group_id is not None:
            matched = [row for row in authorized if row[2].id == group_id]
            if not matched:
                if is_admin:
                    raise NotFoundError(f"Staff {staff_id} is not assigned to active group {group_id}")
                raise PermissionDeniedError("无权访问未授权群组的统计数据。")
            if not is_admin and await self._is_explicitly_denied_statistics(
                group_id, actor_user_id
            ):
                raise PermissionDeniedError("您在该群组的 STATISTICS_VIEW 权限已被拒绝。")
            target_rows = matched
        else:
            if not is_admin:
                target_rows = []
                for row in authorized:
                    if not await self._is_explicitly_denied_statistics(
                        row[2].id, actor_user_id
                    ):
                        target_rows.append(row)
            else:
                target_rows = authorized

        today_utc = datetime.now(UTC).date()
        groups_out: list[StaffGroupStatisticsItem] = []
        total_visits = 0
        total_new = 0
        all_inter_ids: set[int] = set()
        all_svc_ids: set[int] = set()
        total_packets = 0
        total_participants = 0
        total_points = ZERO

        for _, bot, grp in target_rows:
            metrics = await self._staff_repo.compute_group_metrics(
                staff_id=staff_id,
                bot_id=bot.id,
                group_id=grp.id,
                start_dt=start_dt,
                end_dt=end_dt,
            )
            if sync_snapshot and start_date is None and end_date is None:
                await self._staff_repo.upsert_daily_statistic(
                    staff_id=staff_id,
                    bot_id=bot.id,
                    group_id=grp.id,
                    stat_date=today_utc,
                    invite_visits_count=metrics["invite_visits_count"],
                    new_users_count=metrics["new_users_count"],
                    active_users_count=metrics["active_users_count"],
                    packets_count=metrics["packets_count"],
                    packet_participants_count=metrics["packet_participants_count"],
                )
            total_visits += metrics["invite_visits_count"]
            total_new += metrics["new_users_count"]
            all_inter_ids.update(metrics["_inter_ids"])
            all_svc_ids.update(metrics["_svc_ids"])
            total_packets += metrics["packets_count"]
            total_participants += metrics["packet_participants_count"]
            total_points = (total_points + metrics["total_packet_points"]).quantize(TWO_PLACES)
            groups_out.append(
                StaffGroupStatisticsItem(
                    staff_id=staff_id,
                    bot_id=bot.id,
                    bot_username=bot.bot_username,
                    group_id=grp.id,
                    group_name=grp.group_name,
                    invite_visits_count=metrics["invite_visits_count"],
                    new_users_count=metrics["new_users_count"],
                    interaction_active_users_count=metrics["interaction_active_users_count"],
                    service_active_users_count=metrics["service_active_users_count"],
                    active_users_count=metrics["active_users_count"],
                    packets_count=metrics["packets_count"],
                    packet_participants_count=metrics["packet_participants_count"],
                    total_packet_points=metrics["total_packet_points"],
                )
            )

        if sync_snapshot and start_date is None and end_date is None:
            await self._session.commit()

        return StaffStatisticsResponse(
            staff_id=staff_id,
            staff_user_id=staff.user_id,
            start_date=start_date,
            end_date=end_date,
            total_invite_visits=total_visits,
            total_new_users=total_new,
            total_interaction_active_users=len(all_inter_ids),
            total_service_active_users=len(all_svc_ids),
            total_active_users=len(all_inter_ids | all_svc_ids),
            total_packets=total_packets,
            total_packet_participants=total_participants,
            total_packet_points=total_points,
            groups=groups_out,
        )

    # -------------------- Manual Reward Reviews (No Auto-Commission) -------------------- #
    async def create_reward_review(
        self,
        *,
        staff_id: int,
        period_start: date,
        period_end: date,
        reward_points: Decimal | str | int,
        review_note: str | None = None,
        operator_id: int,
        source_info: dict[str, Any] | None = None,
    ) -> StaffRewardReviewResponse:
        await self._require_active_admin(operator_id)
        if period_end < period_start:
            raise ValidationError("period_end must be greater than or equal to period_start")
        if await self._staff_repo.get_by_id(staff_id) is None:
            raise NotFoundError(f"Staff {staff_id} not found")
        parsed_pts = parse_decimal_amount(
            reward_points, field_name="reward_points", allow_zero=True
        )
        clean_note = review_note.strip() if review_note else None
        review = await self._staff_repo.create_reward_review(
            staff_id=staff_id,
            period_start=period_start,
            period_end=period_end,
            reward_points=parsed_pts,
            review_status=RewardReviewStatus.PENDING.value,
            review_note=clean_note,
        )
        await self._audit_repo.record(
            action_type="STAFF_REWARD_REVIEW_CREATE",
            target_type="staff_reward_review",
            target_id=review.id,
            operator_id=operator_id,
            after_data={
                "staff_id": staff_id,
                "period_start": period_start.isoformat(),
                "period_end": period_end.isoformat(),
                "reward_points": format_points(parsed_pts),
                "review_status": RewardReviewStatus.PENDING.value,
            },
            source_info=source_info,
        )
        await self._session.commit()
        return StaffRewardReviewResponse.model_validate(review)

    async def decide_reward_review(
        self,
        *,
        review_id: int,
        review_status: RewardReviewStatus,
        review_note: str | None = None,
        operator_id: int,
        source_info: dict[str, Any] | None = None,
    ) -> StaffRewardReviewResponse:
        await self._require_active_admin(operator_id)
        if review_status not in {RewardReviewStatus.APPROVED, RewardReviewStatus.REJECTED}:
            raise ValidationError("review_status must be APPROVED or REJECTED")
        review = await self._staff_repo.get_reward_review_for_update(review_id)
        if review is None:
            raise NotFoundError(f"Reward review {review_id} not found")
        if review.review_status != RewardReviewStatus.PENDING.value:
            raise ConflictError("该奖励审核单已处理，禁止重复审核。")

        before_status = review.review_status
        review.review_status = review_status.value
        review.reviewer_id = operator_id
        review.reviewed_at = datetime.now(UTC)
        if review_note is not None:
            review.review_note = review_note.strip() or None

        await self._audit_repo.record(
            action_type="STAFF_REWARD_REVIEW_DECIDE",
            target_type="staff_reward_review",
            target_id=review.id,
            operator_id=operator_id,
            before_data={"review_status": before_status},
            after_data={
                "staff_id": review.staff_id,
                "review_status": review_status.value,
                "reward_points": format_points(Decimal(review.reward_points)),
                "review_note": review.review_note,
            },
            source_info=source_info,
        )
        await self._session.commit()
        return StaffRewardReviewResponse.model_validate(review)

    async def list_reward_reviews(
        self,
        *,
        actor_user_id: int,
        staff_id: int | None = None,
        review_status: RewardReviewStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> StaffRewardReviewListResponse:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")

        is_admin = await self._bot_repo.is_active_admin_user_id(actor_user_id)
        scoped_staff_id = staff_id
        if not is_admin:
            own_staff = await self._staff_repo.get_active_by_user_id(actor_user_id)
            if own_staff is None:
                raise PermissionDeniedError("无权查看奖励审核记录。")
            if staff_id is not None and staff_id != own_staff.id:
                raise PermissionDeniedError("无权查看其他工作人员的奖励审核记录。")
            scoped_staff_id = own_staff.id

        rows, total = await self._staff_repo.list_reward_reviews(
            staff_id=scoped_staff_id,
            review_status=review_status.value if review_status is not None else None,
            page=page,
            page_size=page_size,
        )
        return StaffRewardReviewListResponse(
            items=[StaffRewardReviewResponse.model_validate(r) for r in rows],
            total=total,
            page=page,
            page_size=page_size,
        )
