"""Unified PermissionService implementing single-source RBAC with deny-first precedence."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, PermissionDeniedError, ValidationError
from app.models.bot import AdminPermission, GroupPermission
from app.models.enums import (
    AdminPermissionCode,
    AdminRole,
    GroupPermissionCode,
    GroupRoleName,
    PermissionEffect,
    UserStatus,
)
from app.repositories.audit_repository import AuditRepository
from app.repositories.permission_repository import PermissionRepository


def _evaluate_effects(
    user_effect: PermissionEffect | None,
    role_effect: PermissionEffect | None,
) -> bool:
    """Apply frozen precedence: explicit DENY > user ALLOW > role ALLOW > default deny."""
    if user_effect == PermissionEffect.DENY or role_effect == PermissionEffect.DENY:
        return False
    if user_effect == PermissionEffect.ALLOW:
        return True
    if role_effect == PermissionEffect.ALLOW:
        return True
    return False


def _validate_target_xor(
    *,
    role_name: str | None,
    user_id: int | None,
) -> None:
    if (role_name is None) == (user_id is None):
        raise ValidationError("Specify exactly one of role_name or user_id")


class PermissionService:
    """Single source of truth for platform admin and group permissions."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repo = PermissionRepository(session)
        self._audit_repo = AuditRepository(session)

    async def is_super_admin(self, user_id: int) -> bool:
        """Return True only for active users with active SUPER_ADMIN role."""
        admin = await self._repo.get_active_admin(user_id)
        return admin is not None and admin.admin_role == AdminRole.SUPER_ADMIN.value

    async def check_admin_permission(
        self,
        user_id: int,
        permission_code: AdminPermissionCode,
    ) -> bool:
        """Check independent admin permission (POINT_GRANT / POINT_DEDUCT); default deny."""
        admin = await self._repo.get_active_admin(user_id)
        if admin is None:
            return False
        user_effect, role_effect = await self._repo.get_admin_permission_effects(
            user_id=user_id,
            admin_role=admin.admin_role,
            permission_code=permission_code.value,
        )
        return _evaluate_effects(user_effect, role_effect)

    async def require_admin_permission(
        self,
        user_id: int,
        permission_code: AdminPermissionCode,
    ) -> None:
        if not await self.check_admin_permission(user_id, permission_code):
            raise PermissionDeniedError(
                f"Missing required admin permission: {permission_code.value}",
                details={"permission_code": permission_code.value, "user_id": user_id},
            )

    async def check_group_permission(
        self,
        group_id: int,
        user_id: int,
        permission_code: GroupPermissionCode,
        *,
        role_name: GroupRoleName | None = None,
    ) -> bool:
        """Check group permission strictly from group_permissions (never group_bot_configs)."""
        user = await self._repo.get_user(user_id)
        if user is None or user.status != UserStatus.ACTIVE.value:
            return False
        effective_role = role_name or await self._repo.resolve_group_role(group_id, user_id)
        user_effect, role_effect = await self._repo.get_group_permission_effects(
            group_id=group_id,
            user_id=user_id,
            role_name=effective_role.value,
            permission_code=permission_code.value,
        )
        return _evaluate_effects(user_effect, role_effect)

    async def require_group_permission(
        self,
        group_id: int,
        user_id: int,
        permission_code: GroupPermissionCode,
        *,
        role_name: GroupRoleName | None = None,
    ) -> None:
        if not await self.check_group_permission(
            group_id,
            user_id,
            permission_code,
            role_name=role_name,
        ):
            raise PermissionDeniedError(
                f"Missing required group permission: {permission_code.value}",
                details={
                    "group_id": group_id,
                    "user_id": user_id,
                    "permission_code": permission_code.value,
                },
            )

    async def list_admin_permissions(self) -> list[AdminPermission]:
        return await self._repo.list_admin_permissions()

    async def list_group_permissions(self, group_id: int) -> list[GroupPermission]:
        group = await self._repo.get_group(group_id)
        if group is None:
            raise NotFoundError(f"Group {group_id} not found")
        return await self._repo.list_group_permissions(group_id)

    async def set_admin_permission(
        self,
        *,
        permission_code: AdminPermissionCode,
        effect: PermissionEffect,
        operator_id: int,
        role_name: AdminRole | None = None,
        user_id: int | None = None,
        source_info: dict[str, Any] | None = None,
    ) -> AdminPermission:
        role_value = role_name.value if role_name is not None else None
        _validate_target_xor(role_name=role_value, user_id=user_id)

        if user_id is not None and await self._repo.get_user(user_id) is None:
            raise NotFoundError(f"User {user_id} not found")

        row, before_data = await self._repo.upsert_admin_permission(
            permission_code=permission_code.value,
            effect=effect.value,
            role_name=role_value,
            user_id=user_id,
            updated_by=operator_id,
        )
        await self._audit_repo.record(
            action_type="ADMIN_PERMISSION_SET",
            target_type="admin_permission",
            target_id=row.id,
            operator_id=operator_id,
            before_data=before_data,
            after_data={
                "id": row.id,
                "role_name": row.role_name,
                "user_id": row.user_id,
                "permission_code": row.permission_code,
                "effect": row.effect,
            },
            source_info=source_info,
        )
        await self._session.commit()
        await self._session.refresh(row)
        return row

    async def delete_admin_permission(
        self,
        *,
        permission_code: AdminPermissionCode,
        operator_id: int,
        role_name: AdminRole | None = None,
        user_id: int | None = None,
        source_info: dict[str, Any] | None = None,
    ) -> None:
        role_value = role_name.value if role_name is not None else None
        _validate_target_xor(role_name=role_value, user_id=user_id)

        row = await self._repo.get_admin_permission_row(
            permission_code=permission_code.value,
            role_name=role_value,
            user_id=user_id,
        )
        if row is None:
            raise NotFoundError("Admin permission rule not found")

        before_data = {
            "id": row.id,
            "role_name": row.role_name,
            "user_id": row.user_id,
            "permission_code": row.permission_code,
            "effect": row.effect,
        }
        await self._audit_repo.record(
            action_type="ADMIN_PERMISSION_DELETE",
            target_type="admin_permission",
            target_id=row.id,
            operator_id=operator_id,
            before_data=before_data,
            after_data=None,
            source_info=source_info,
        )
        await self._repo.delete_admin_permission(row)
        await self._session.commit()

    async def set_group_permission(
        self,
        *,
        group_id: int,
        permission_code: GroupPermissionCode,
        effect: PermissionEffect,
        operator_id: int | None = None,
        role_name: GroupRoleName | None = None,
        user_id: int | None = None,
        source_info: dict[str, Any] | None = None,
    ) -> GroupPermission:
        role_value = role_name.value if role_name is not None else None
        _validate_target_xor(role_name=role_value, user_id=user_id)

        if await self._repo.get_group(group_id) is None:
            raise NotFoundError(f"Group {group_id} not found")
        if user_id is not None and await self._repo.get_user(user_id) is None:
            raise NotFoundError(f"User {user_id} not found")

        row, before_data = await self._repo.upsert_group_permission(
            group_id=group_id,
            permission_code=permission_code.value,
            effect=effect.value,
            role_name=role_value,
            user_id=user_id,
            updated_by=operator_id,
        )
        await self._audit_repo.record(
            action_type="GROUP_PERMISSION_SET",
            target_type="group_permission",
            target_id=row.id,
            operator_id=operator_id,
            before_data=before_data,
            after_data={
                "id": row.id,
                "group_id": row.group_id,
                "role_name": row.role_name,
                "user_id": row.user_id,
                "permission_code": row.permission_code,
                "effect": row.effect,
            },
            source_info=source_info,
        )
        await self._session.commit()
        await self._session.refresh(row)
        return row

    async def delete_group_permission(
        self,
        *,
        group_id: int,
        permission_code: GroupPermissionCode,
        operator_id: int | None = None,
        role_name: GroupRoleName | None = None,
        user_id: int | None = None,
        source_info: dict[str, Any] | None = None,
    ) -> None:
        role_value = role_name.value if role_name is not None else None
        _validate_target_xor(role_name=role_value, user_id=user_id)

        row = await self._repo.get_group_permission_row(
            group_id=group_id,
            permission_code=permission_code.value,
            role_name=role_value,
            user_id=user_id,
        )
        if row is None:
            raise NotFoundError("Group permission rule not found")

        before_data = {
            "id": row.id,
            "group_id": row.group_id,
            "role_name": row.role_name,
            "user_id": row.user_id,
            "permission_code": row.permission_code,
            "effect": row.effect,
        }
        await self._audit_repo.record(
            action_type="GROUP_PERMISSION_DELETE",
            target_type="group_permission",
            target_id=row.id,
            operator_id=operator_id,
            before_data=before_data,
            after_data=None,
            source_info=source_info,
        )
        await self._repo.delete_group_permission(row)
        await self._session.commit()
