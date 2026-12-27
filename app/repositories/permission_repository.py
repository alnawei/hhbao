"""Repository for single-source group_permissions and admin_permissions tables."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bot import AdminPermission, GroupPermission, TelegramGroup
from app.models.enums import (
    AdminStatus,
    AssignmentRole,
    AssignmentStatus,
    GroupRoleName,
    GroupStatus,
    PermissionEffect,
    StaffStatus,
    UserStatus,
)
from app.models.staff import BotAssignment, StaffMember
from app.models.user import AdminUser, User


class PermissionRepository:
    """Data access layer for RBAC lookups and mutations (never reads group_bot_configs)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_user(self, user_id: int) -> User | None:
        return await self._session.get(User, user_id)

    async def get_group(self, group_id: int) -> TelegramGroup | None:
        return await self._session.get(TelegramGroup, group_id)

    async def get_active_admin(self, user_id: int) -> AdminUser | None:
        stmt = (
            select(AdminUser)
            .join(User, User.id == AdminUser.user_id)
            .where(
                AdminUser.user_id == user_id,
                AdminUser.status == AdminStatus.ACTIVE.value,
                User.status == UserStatus.ACTIVE.value,
            )
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def resolve_group_role(self, group_id: int, user_id: int) -> GroupRoleName:
        """Resolve a user's effective role in a group from active admin/staff assignments."""
        active_admin = await self.get_active_admin(user_id)
        if active_admin is not None:
            return GroupRoleName.ADMIN

        stmt = (
            select(BotAssignment.assignment_role)
            .join(StaffMember, StaffMember.id == BotAssignment.staff_id)
            .join(
                TelegramGroup,
                TelegramGroup.interaction_bot_id == BotAssignment.bot_id,
            )
            .where(
                TelegramGroup.id == group_id,
                TelegramGroup.status == GroupStatus.ACTIVE.value,
                TelegramGroup.interaction_bot_id.is_not(None),
                StaffMember.user_id == user_id,
                StaffMember.staff_status == StaffStatus.ACTIVE.value,
                BotAssignment.status == AssignmentStatus.ACTIVE.value,
            )
        )
        role = (await self._session.execute(stmt)).scalar_one_or_none()
        if role == AssignmentRole.PRIMARY.value:
            return GroupRoleName.STAFF
        if role == AssignmentRole.ASSISTANT.value:
            return GroupRoleName.ASSISTANT
        return GroupRoleName.USER

    async def get_admin_permission_effects(
        self,
        *,
        user_id: int,
        admin_role: str,
        permission_code: str,
    ) -> tuple[PermissionEffect | None, PermissionEffect | None]:
        """Return (user_override_effect, role_default_effect) for an admin permission."""
        user_stmt = select(AdminPermission.effect).where(
            AdminPermission.user_id == user_id,
            AdminPermission.permission_code == permission_code,
        )
        role_stmt = select(AdminPermission.effect).where(
            AdminPermission.user_id.is_(None),
            AdminPermission.role_name == admin_role,
            AdminPermission.permission_code == permission_code,
        )
        user_raw = (await self._session.execute(user_stmt)).scalar_one_or_none()
        role_raw = (await self._session.execute(role_stmt)).scalar_one_or_none()
        return (
            PermissionEffect(user_raw) if user_raw is not None else None,
            PermissionEffect(role_raw) if role_raw is not None else None,
        )

    async def get_group_permission_effects(
        self,
        *,
        group_id: int,
        user_id: int,
        role_name: str,
        permission_code: str,
    ) -> tuple[PermissionEffect | None, PermissionEffect | None]:
        """Return (user_override_effect, role_default_effect) for a group permission."""
        user_stmt = select(GroupPermission.effect).where(
            GroupPermission.group_id == group_id,
            GroupPermission.user_id == user_id,
            GroupPermission.permission_code == permission_code,
        )
        role_stmt = select(GroupPermission.effect).where(
            GroupPermission.group_id == group_id,
            GroupPermission.user_id.is_(None),
            GroupPermission.role_name == role_name,
            GroupPermission.permission_code == permission_code,
        )
        user_raw = (await self._session.execute(user_stmt)).scalar_one_or_none()
        role_raw = (await self._session.execute(role_stmt)).scalar_one_or_none()
        return (
            PermissionEffect(user_raw) if user_raw is not None else None,
            PermissionEffect(role_raw) if role_raw is not None else None,
        )

    async def get_admin_permission_row(
        self,
        *,
        permission_code: str,
        role_name: str | None = None,
        user_id: int | None = None,
    ) -> AdminPermission | None:
        if user_id is not None:
            stmt = select(AdminPermission).where(
                AdminPermission.user_id == user_id,
                AdminPermission.permission_code == permission_code,
            )
        else:
            stmt = select(AdminPermission).where(
                AdminPermission.user_id.is_(None),
                AdminPermission.role_name == role_name,
                AdminPermission.permission_code == permission_code,
            )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_admin_permissions(self) -> list[AdminPermission]:
        stmt = select(AdminPermission).order_by(
            AdminPermission.permission_code.asc(),
            AdminPermission.id.asc(),
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def upsert_admin_permission(
        self,
        *,
        permission_code: str,
        effect: str,
        role_name: str | None = None,
        user_id: int | None = None,
        updated_by: int | None = None,
    ) -> tuple[AdminPermission, dict[str, object] | None]:
        existing = await self.get_admin_permission_row(
            permission_code=permission_code,
            role_name=role_name,
            user_id=user_id,
        )
        if existing is not None:
            before = {
                "id": existing.id,
                "role_name": existing.role_name,
                "user_id": existing.user_id,
                "permission_code": existing.permission_code,
                "effect": existing.effect,
            }
            existing.effect = effect
            existing.updated_by = updated_by
            await self._session.flush()
            return existing, before

        row = AdminPermission(
            role_name=role_name,
            user_id=user_id,
            permission_code=permission_code,
            effect=effect,
            updated_by=updated_by,
        )
        self._session.add(row)
        await self._session.flush()
        return row, None

    async def delete_admin_permission(self, row: AdminPermission) -> None:
        await self._session.delete(row)
        await self._session.flush()

    async def get_group_permission_row(
        self,
        *,
        group_id: int,
        permission_code: str,
        role_name: str | None = None,
        user_id: int | None = None,
    ) -> GroupPermission | None:
        if user_id is not None:
            stmt = select(GroupPermission).where(
                GroupPermission.group_id == group_id,
                GroupPermission.user_id == user_id,
                GroupPermission.permission_code == permission_code,
            )
        else:
            stmt = select(GroupPermission).where(
                GroupPermission.group_id == group_id,
                GroupPermission.user_id.is_(None),
                GroupPermission.role_name == role_name,
                GroupPermission.permission_code == permission_code,
            )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_group_permissions(self, group_id: int) -> list[GroupPermission]:
        stmt = (
            select(GroupPermission)
            .where(GroupPermission.group_id == group_id)
            .order_by(GroupPermission.permission_code.asc(), GroupPermission.id.asc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def upsert_group_permission(
        self,
        *,
        group_id: int,
        permission_code: str,
        effect: str,
        role_name: str | None = None,
        user_id: int | None = None,
        updated_by: int | None = None,
    ) -> tuple[GroupPermission, dict[str, object] | None]:
        existing = await self.get_group_permission_row(
            group_id=group_id,
            permission_code=permission_code,
            role_name=role_name,
            user_id=user_id,
        )
        if existing is not None:
            before = {
                "id": existing.id,
                "group_id": existing.group_id,
                "role_name": existing.role_name,
                "user_id": existing.user_id,
                "permission_code": existing.permission_code,
                "effect": existing.effect,
            }
            existing.effect = effect
            existing.updated_by = updated_by
            await self._session.flush()
            return existing, before

        row = GroupPermission(
            group_id=group_id,
            role_name=role_name,
            user_id=user_id,
            permission_code=permission_code,
            effect=effect,
            updated_by=updated_by,
        )
        self._session.add(row)
        await self._session.flush()
        return row, None

    async def delete_group_permission(self, row: GroupPermission) -> None:
        await self._session.delete(row)
        await self._session.flush()
