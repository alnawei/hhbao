"""Shared aiogram 3 middlewares for Bot context injection, callback deduplication, and group binding guard."""

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import PermissionDeniedError
from app.core.logging import get_logger
from app.models.enums import BotType
from app.services.group_service import GroupService

logger = get_logger(__name__)

GROUP_CHAT_TYPES = frozenset({"group", "supergroup"})


class BotContextMiddleware(BaseMiddleware):
    """Inject runtime Bot identity, session factory, manager, and Redis into handlers."""

    def __init__(
        self,
        *,
        bot_id: int,
        bot_type: BotType,
        session_factory: async_sessionmaker[AsyncSession],
        redis_client: Redis | None = None,
        bot_manager: Any = None,
        token_cipher: Any = None,
        token_verifier: Any = None,
    ) -> None:
        self._bot_id = bot_id
        self._bot_type = bot_type
        self._session_factory = session_factory
        self._redis_client = redis_client
        self._bot_manager = bot_manager
        self._token_cipher = token_cipher
        self._token_verifier = token_verifier

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        data["bot_id"] = self._bot_id
        data["bot_type"] = self._bot_type
        data["session_factory"] = self._session_factory
        data["redis_client"] = self._redis_client
        data["bot_manager"] = self._bot_manager
        data["token_cipher"] = self._token_cipher
        data["token_verifier"] = self._token_verifier
        return await handler(event, data)


class CallbackAntiReplayMiddleware(BaseMiddleware):
    """Prevent duplicate callback submissions using Redis SET NX EX."""

    def __init__(self, ttl_seconds: int = 60) -> None:
        self._ttl_seconds = ttl_seconds

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        redis_client: Redis | None = data.get("redis_client")
        bot_id: int | None = data.get("bot_id")
        if isinstance(event, CallbackQuery) and redis_client is not None and bot_id is not None:
            dedup_key = f"hhbao:cb_dedup:{bot_id}:{event.id}"
            acquired = await redis_client.set(dedup_key, "1", nx=True, ex=self._ttl_seconds)
            if not acquired:
                logger.info("callback_duplicate_blocked", bot_id=bot_id, callback_id=event.id)
                await event.answer("请勿重复提交。", show_alert=False)
                return None
        return await handler(event, data)


class GroupBindingGuardMiddleware(BaseMiddleware):
    """Enforce strict active Bot <-> group binding for all group interaction handlers."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        chat_type: str | None = None
        chat_id: int | None = None

        if isinstance(event, Message):
            chat_type = event.chat.type
            chat_id = event.chat.id
        elif isinstance(event, CallbackQuery) and event.message is not None:
            chat_type = event.message.chat.type
            chat_id = event.message.chat.id

        if chat_type in GROUP_CHAT_TYPES and chat_id is not None:
            session_factory: async_sessionmaker[AsyncSession] = data["session_factory"]
            bot_id: int = data["bot_id"]
            async with session_factory() as session:
                group_service = GroupService(session)
                try:
                    bound_group = await group_service.verify_bot_group_binding(bot_id, chat_id)
                except PermissionDeniedError:
                    logger.warning(
                        "unauthorized_group_interaction_blocked",
                        bot_id=bot_id,
                        telegram_chat_id=chat_id,
                    )
                    if isinstance(event, CallbackQuery):
                        await event.answer("当前群组未授权绑定此 Bot。", show_alert=True)
                    elif isinstance(event, Message):
                        await event.answer("当前群组未授权绑定此 Bot。")
                    return None
                data["bound_group"] = bound_group

        return await handler(event, data)
