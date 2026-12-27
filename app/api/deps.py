"""Shared FastAPI dependencies for API key auth, operator validation, and service wiring."""

import hmac

from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.bots.manager import BotManager
from app.core.database import create_session_factory, get_db_session
from app.core.exceptions import AuthenticationError, PermissionDeniedError, ValidationError
from app.services.alert_service import AlertService
from app.services.audit_service import AuditService
from app.services.bot_service import BotService
from app.services.claim_service import ClaimService
from app.services.group_service import GroupService
from app.services.invitation_service import InvitationService
from app.services.packet_service import PacketService
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.round_service import RoundService
from app.services.staff_fund_service import StaffFundService
from app.services.staff_service import StaffService
from app.services.statistics_service import StatisticsService
from app.services.task_recovery_service import TaskRecoveryService
from app.services.user_service import UserService


async def require_api_key(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> None:
    """Authenticate internal management API requests with constant-time key verification."""
    expected_key: str = request.app.state.settings.api_secret_key
    if not expected_key or x_api_key is None or not hmac.compare_digest(expected_key, x_api_key):
        raise AuthenticationError("Invalid or missing X-API-Key")


def get_bot_manager(request: Request) -> BotManager:
    """Return the application-scoped BotManager instance."""
    return request.app.state.bot_manager


def get_bot_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> BotService:
    """Construct a BotService bound to the request session and app components."""
    return BotService(
        session,
        token_cipher=getattr(request.app.state, "token_cipher", None),
        token_verifier=getattr(request.app.state, "token_verifier", None),
        bot_manager=getattr(request.app.state, "bot_manager", None),
    )


def get_group_service(
    session: AsyncSession = Depends(get_db_session),
) -> GroupService:
    """Construct a GroupService bound to the request session."""
    return GroupService(session)


def get_permission_service(
    session: AsyncSession = Depends(get_db_session),
) -> PermissionService:
    """Construct a PermissionService bound to the request session."""
    return PermissionService(session)


def get_user_service(
    session: AsyncSession = Depends(get_db_session),
) -> UserService:
    """Construct a UserService bound to the request session."""
    return UserService(session)


def get_point_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> PointService:
    """Construct a PointService wired with BotManager as best-effort user notifier."""
    return PointService(
        session,
        notifier=getattr(request.app.state, "bot_manager", None),
    )


def get_staff_fund_service(
    session: AsyncSession = Depends(get_db_session),
) -> StaffFundService:
    """Construct a StaffFundService bound to the request session."""
    return StaffFundService(session)


def get_staff_service(
    session: AsyncSession = Depends(get_db_session),
) -> StaffService:
    """Construct a StaffService bound to the request session."""
    return StaffService(session)


def get_invitation_service(
    session: AsyncSession = Depends(get_db_session),
) -> InvitationService:
    """Construct an InvitationService bound to the request session."""
    return InvitationService(session)


def get_packet_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> PacketService:
    """Construct a PacketService wired with BotManager as Telegram packet publisher."""
    return PacketService(
        session,
        publisher=getattr(request.app.state, "bot_manager", None),
    )


def get_claim_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> ClaimService:
    """Construct a ClaimService wired with BotManager as publisher and offer notifier."""
    bot_manager = getattr(request.app.state, "bot_manager", None)
    return ClaimService(
        session,
        publisher=bot_manager,
        offer_notifier=bot_manager,
    )


def get_round_service(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> RoundService:
    """Construct a RoundService wired with BotManager as publisher and private offer notifier."""
    bot_manager = getattr(request.app.state, "bot_manager", None)
    return RoundService(
        session,
        publisher=bot_manager,
        offer_notifier=bot_manager,
    )


def get_statistics_service(
    session: AsyncSession = Depends(get_db_session),
) -> StatisticsService:
    """Construct a StatisticsService bound to the request session."""
    return StatisticsService(session)


def get_audit_service(
    session: AsyncSession = Depends(get_db_session),
) -> AuditService:
    """Construct an AuditService bound to the request session."""
    return AuditService(session)


def get_alert_service() -> AlertService:
    """Construct an AlertService instance."""
    return AlertService()


def get_task_recovery_service(request: Request) -> TaskRecoveryService:
    """Return the app-scoped TaskRecoveryService (or lazily construct one for ASGI test apps)."""
    existing: TaskRecoveryService | None = getattr(
        request.app.state, "task_recovery_service", None
    )
    if existing is not None:
        return existing
    sf = getattr(request.app.state, "session_factory", None)
    if sf is None:
        sf = create_session_factory(request.app.state.db_engine)
    bot_manager = getattr(request.app.state, "bot_manager", None)
    return TaskRecoveryService(
        session_factory=sf,
        publisher=bot_manager,
        offer_notifier=bot_manager,
    )


async def get_optional_operator_id(
    x_operator_user_id: int | None = Header(default=None, alias="X-Operator-User-Id"),
    bot_service: BotService = Depends(get_bot_service),
) -> int | None:
    """If X-Operator-User-Id is provided, verify it belongs to an active platform admin."""
    if x_operator_user_id is None:
        return None
    if not await bot_service.is_active_admin_user_id(x_operator_user_id):
        raise PermissionDeniedError("Operator user is not an active platform administrator")
    return x_operator_user_id


async def require_operator_id(
    x_operator_user_id: int | None = Header(default=None, alias="X-Operator-User-Id"),
    bot_service: BotService = Depends(get_bot_service),
) -> int:
    """Require X-Operator-User-Id identifying an active platform administrator."""
    if x_operator_user_id is None:
        raise AuthenticationError("Missing required X-Operator-User-Id header")
    if not await bot_service.is_active_admin_user_id(x_operator_user_id):
        raise PermissionDeniedError("Operator user is not an active platform administrator")
    return x_operator_user_id


async def require_telegram_user_id(
    x_telegram_user_id: int | None = Header(default=None, alias="X-Telegram-User-Id"),
) -> int:
    """Require X-Telegram-User-Id header for read-only self-service endpoints."""
    if x_telegram_user_id is None or x_telegram_user_id <= 0:
        raise AuthenticationError("Missing or invalid X-Telegram-User-Id header")
    return x_telegram_user_id


async def resolve_actor_user_id(
    x_operator_user_id: int | None = Header(default=None, alias="X-Operator-User-Id"),
    x_telegram_user_id: int | None = Header(default=None, alias="X-Telegram-User-Id"),
    bot_service: BotService = Depends(get_bot_service),
    user_service: UserService = Depends(get_user_service),
) -> int:
    """Resolve internal actor user_id from active admin header or Telegram user ID header."""
    if x_operator_user_id is not None:
        if not await bot_service.is_active_admin_user_id(x_operator_user_id):
            raise PermissionDeniedError("Operator user is not an active platform administrator")
        return x_operator_user_id
    if x_telegram_user_id is not None and x_telegram_user_id > 0:
        detail = await user_service.get_user_detail_by_telegram_id(x_telegram_user_id)
        return detail.id
    raise AuthenticationError("Provide X-Operator-User-Id or X-Telegram-User-Id header")


async def require_idempotency_key(
    x_idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
) -> str:
    """Require non-blank X-Idempotency-Key header for mutating point API calls."""
    if x_idempotency_key is None or not x_idempotency_key.strip():
        raise ValidationError("Missing required X-Idempotency-Key header")
    clean = x_idempotency_key.strip()
    if len(clean) > 100:
        raise ValidationError("X-Idempotency-Key must be at most 100 characters")
    return clean
