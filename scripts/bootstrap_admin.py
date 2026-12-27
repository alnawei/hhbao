"""Idempotent CLI to bootstrap a platform administrator and optional point permissions."""

import argparse
import asyncio
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.database import create_engine_from_settings, create_session_factory
from app.models.enums import (
    AdminPermissionCode,
    AdminRole,
    AdminStatus,
    PermissionEffect,
    UserStatus,
)
from app.models.point import PointAccount
from app.models.user import AdminUser, User
from app.repositories.audit_repository import AuditRepository
from app.services.permission_service import PermissionService


async def bootstrap_admin(
    session: AsyncSession,
    *,
    telegram_user_id: int,
    first_name: str,
    username: str | None = None,
    role: AdminRole = AdminRole.SUPER_ADMIN,
    grant_point_permissions: bool = True,
) -> dict[str, Any]:
    """Idempotently create or promote a Telegram user to an active platform administrator."""
    if telegram_user_id <= 0:
        raise ValueError("telegram_user_id must be a positive integer")
    clean_first_name = first_name.strip()
    if not clean_first_name:
        raise ValueError("first_name must not be blank")
    clean_username = username.strip().lstrip("@") if username and username.strip() else None

    created_user = False
    created_admin = False

    user = (
        await session.execute(select(User).where(User.telegram_user_id == telegram_user_id))
    ).scalar_one_or_none()
    if user is None:
        user = User(
            telegram_user_id=telegram_user_id,
            first_name=clean_first_name,
            username=clean_username,
            status=UserStatus.ACTIVE.value,
        )
        session.add(user)
        await session.flush()
        created_user = True
    else:
        user.first_name = clean_first_name
        if clean_username is not None:
            user.username = clean_username
        user.status = UserStatus.ACTIVE.value
        await session.flush()

    point_account = (
        await session.execute(select(PointAccount).where(PointAccount.user_id == user.id))
    ).scalar_one_or_none()
    if point_account is None:
        session.add(PointAccount(user_id=user.id))
        await session.flush()

    admin_user = (
        await session.execute(select(AdminUser).where(AdminUser.user_id == user.id))
    ).scalar_one_or_none()
    before_admin: dict[str, Any] | None = None
    if admin_user is None:
        admin_user = AdminUser(
            user_id=user.id,
            admin_role=role.value,
            status=AdminStatus.ACTIVE.value,
        )
        session.add(admin_user)
        await session.flush()
        created_admin = True
    else:
        before_admin = {
            "admin_role": admin_user.admin_role,
            "status": admin_user.status,
        }
        admin_user.admin_role = role.value
        admin_user.status = AdminStatus.ACTIVE.value
        await session.flush()

    granted_permissions: list[str] = []
    perm_service = PermissionService(session)
    if grant_point_permissions:
        for perm_code in (AdminPermissionCode.POINT_GRANT, AdminPermissionCode.POINT_DEDUCT):
            await perm_service.set_admin_permission(
                permission_code=perm_code,
                effect=PermissionEffect.ALLOW,
                user_id=user.id,
                operator_id=user.id,
                source_info={"channel": "bootstrap_admin_cli"},
            )
            granted_permissions.append(perm_code.value)

    await AuditRepository(session).record(
        operator_id=user.id,
        action_type="ADMIN_BOOTSTRAP",
        target_type="admin_user",
        target_id=admin_user.id,
        before_data=before_admin,
        after_data={
            "user_id": user.id,
            "telegram_user_id": user.telegram_user_id,
            "admin_role": admin_user.admin_role,
            "status": admin_user.status,
            "granted_permissions": granted_permissions,
            "created_user": created_user,
            "created_admin": created_admin,
        },
        source_info={"channel": "bootstrap_admin_cli"},
    )
    await session.commit()

    return {
        "user_id": user.id,
        "telegram_user_id": user.telegram_user_id,
        "admin_user_id": admin_user.id,
        "admin_role": admin_user.admin_role,
        "point_permissions_granted": granted_permissions,
        "created_user": created_user,
        "created_admin": created_admin,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Idempotently bootstrap a TG Hongbao 2.0 platform administrator."
    )
    parser.add_argument("--telegram-user-id", type=int, required=True)
    parser.add_argument("--first-name", type=str, required=True)
    parser.add_argument("--username", type=str, default=None)
    parser.add_argument(
        "--role",
        type=str,
        choices=[r.value for r in AdminRole],
        default=AdminRole.SUPER_ADMIN.value,
    )
    parser.add_argument(
        "--no-point-permissions",
        action="store_true",
        help="Do not automatically grant POINT_GRANT and POINT_DEDUCT permissions.",
    )
    return parser.parse_args()


async def _run_cli(args: argparse.Namespace) -> dict[str, Any]:
    settings = get_settings()
    engine = create_engine_from_settings(settings)
    sf = create_session_factory(engine)
    try:
        async with sf() as session:
            return await bootstrap_admin(
                session,
                telegram_user_id=args.telegram_user_id,
                first_name=args.first_name,
                username=args.username,
                role=AdminRole(args.role),
                grant_point_permissions=not args.no_point_permissions,
            )
    finally:
        await engine.dispose()


def main() -> None:
    args = _parse_args()
    result = asyncio.run(_run_cli(args))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
