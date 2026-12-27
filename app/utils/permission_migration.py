"""Legacy group_bot_configs create-flag migration helper (DATABASE.md §6)."""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import GroupPermissionCode, GroupRoleName, PermissionEffect
from app.services.permission_service import PermissionService


@dataclass(frozen=True)
class LegacyGroupCreateFlags:
    """Deprecated permission booleans migrated into single-source group_permissions."""

    allow_user_create: bool
    allow_staff_create: bool
    allow_admin_create: bool


async def migrate_legacy_create_flags(
    session: AsyncSession,
    *,
    group_id: int,
    flags: LegacyGroupCreateFlags,
    operator_id: int,
) -> dict[GroupRoleName, PermissionEffect]:
    """Convert legacy create flags into audited PACKET_CREATE group_permissions rows."""
    permission_service = PermissionService(session)
    mapping: dict[GroupRoleName, bool] = {
        GroupRoleName.USER: flags.allow_user_create,
        GroupRoleName.STAFF: flags.allow_staff_create,
        GroupRoleName.ADMIN: flags.allow_admin_create,
    }
    applied: dict[GroupRoleName, PermissionEffect] = {}
    for role_name, allowed in mapping.items():
        effect = PermissionEffect.ALLOW if allowed else PermissionEffect.DENY
        await permission_service.set_group_permission(
            group_id=group_id,
            permission_code=GroupPermissionCode.PACKET_CREATE,
            effect=effect,
            role_name=role_name,
            operator_id=operator_id,
            source_info={"migration": "legacy_group_bot_configs_create_flags"},
        )
        applied[role_name] = effect
    return applied
