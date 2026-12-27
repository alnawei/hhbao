"""Shared FastAPI dependencies for API key auth, operator validation, and service wiring."""

import hmac

from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.bots.manager import BotManager
from app.core.database import get_db_session
from app.core.exceptions import AuthenticationError, PermissionDeniedError
from app.services.bot_service import BotService
from app.services.group_service import GroupService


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
