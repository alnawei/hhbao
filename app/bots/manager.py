"""Dynamic multi-Bot runtime manager supporting 1 Management + 1 User Service + N Group Bots."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.types import Update
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bots.base import BotContextMiddleware, CallbackAntiReplayMiddleware
from app.bots.group_interaction.router import create_group_interaction_router
from app.bots.management.router import create_management_router
from app.bots.telegram_client import TelegramBotVerifier
from app.bots.user_service.router import create_user_service_router
from app.core.exceptions import NotFoundError, PermissionDeniedError, ValidationError
from app.core.logging import get_logger
from app.core.security import TokenCipher, verify_webhook_secret
from app.models.bot import TelegramBot
from app.models.enums import BotRuntimeStatus, BotStatus, BotType
from app.repositories.bot_repository import BotRepository

logger = get_logger(__name__)


@dataclass
class BotRuntimeSnapshot:
    """In-memory runtime status snapshot for a registered Bot."""

    bot_id: int
    bot_type: BotType
    runtime_status: BotRuntimeStatus
    last_heartbeat_at: datetime | None = None
    last_error: str | None = None


@dataclass
class ManagedBotInstance:
    """Isolated runtime container for a single Telegram Bot."""

    bot_id: int
    telegram_bot_id: int
    bot_type: BotType
    bot_username: str
    webhook_secret: str | None
    bot: Bot
    dispatcher: Dispatcher
    runtime_status: BotRuntimeStatus = BotRuntimeStatus.STOPPED
    last_heartbeat_at: datetime | None = None
    last_error: str | None = None
    polling_task: asyncio.Task[None] | None = field(default=None)


def _build_dispatcher_for_role(
    *,
    bot_id: int,
    bot_type: BotType,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis | None,
    bot_manager: "BotManager",
    token_cipher: TokenCipher | None,
    token_verifier: TelegramBotVerifier | None,
) -> Dispatcher:
    dp = Dispatcher()
    context_mw = BotContextMiddleware(
        bot_id=bot_id,
        bot_type=bot_type,
        session_factory=session_factory,
        redis_client=redis_client,
        bot_manager=bot_manager,
        token_cipher=token_cipher,
        token_verifier=token_verifier,
    )
    dp.update.outer_middleware(context_mw)
    dp.callback_query.outer_middleware(CallbackAntiReplayMiddleware())

    if bot_type == BotType.MANAGEMENT:
        dp.include_router(create_management_router())
    elif bot_type == BotType.USER_SERVICE:
        dp.include_router(create_user_service_router())
    elif bot_type == BotType.GROUP_INTERACTION:
        dp.include_router(create_group_interaction_router())
    else:
        raise ValidationError(f"Unsupported bot_type: {bot_type}")

    return dp


class BotManager:
    """Lifecycle manager running multiple isolated aiogram 3 Bots concurrently."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        token_cipher: TokenCipher | None,
        redis_client: Redis | None = None,
        run_mode: str = "polling",
        webhook_base_url: str = "",
        bot_factory: Callable[[str], Bot] | None = None,
        token_verifier: TelegramBotVerifier | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._token_cipher = token_cipher
        self._redis_client = redis_client
        self._run_mode = run_mode
        self._webhook_base_url = webhook_base_url.rstrip("/")
        self._bot_factory: Callable[[str], Bot] = bot_factory or (lambda token: Bot(token=token))
        self._token_verifier = token_verifier
        self._instances: dict[int, ManagedBotInstance] = {}
        self._lock = asyncio.Lock()

    @property
    def run_mode(self) -> str:
        return self._run_mode

    def is_running(self, bot_id: int) -> bool:
        instance = self._instances.get(bot_id)
        return instance is not None and instance.runtime_status == BotRuntimeStatus.RUNNING

    def get_runtime_snapshot(self, bot_id: int) -> BotRuntimeSnapshot | None:
        instance = self._instances.get(bot_id)
        if instance is None:
            return None
        return BotRuntimeSnapshot(
            bot_id=instance.bot_id,
            bot_type=instance.bot_type,
            runtime_status=instance.runtime_status,
            last_heartbeat_at=instance.last_heartbeat_at,
            last_error=instance.last_error,
        )

    def list_runtime_snapshots(self) -> list[BotRuntimeSnapshot]:
        return [
            BotRuntimeSnapshot(
                bot_id=inst.bot_id,
                bot_type=inst.bot_type,
                runtime_status=inst.runtime_status,
                last_heartbeat_at=inst.last_heartbeat_at,
                last_error=inst.last_error,
            )
            for inst in self._instances.values()
        ]

    async def _persist_runtime_state(
        self,
        bot_id: int,
        *,
        runtime_status: BotRuntimeStatus,
        last_heartbeat_at: datetime | None = None,
        last_error: str | None = None,
        clear_error: bool = False,
    ) -> None:
        async with self._session_factory() as session:
            repo = BotRepository(session)
            bot = await repo.get_by_id(bot_id)
            if bot is None:
                return
            await repo.update_runtime_state(
                bot,
                runtime_status=runtime_status,
                last_heartbeat_at=last_heartbeat_at,
                last_error=last_error,
                clear_error=clear_error,
            )
            await session.commit()

    async def startup_from_database(self) -> None:
        """Start all active Bots stored in DB; isolate failures per Bot."""
        async with self._session_factory() as session:
            active_bots = await BotRepository(session).list_active_bots()
        for bot_record in active_bots:
            try:
                await self.register_and_start_bot(bot_record)
            except Exception as exc:
                logger.warning(
                    "bot_autostart_failed",
                    bot_id=bot_record.id,
                    bot_type=bot_record.bot_type,
                    error_type=type(exc).__name__,
                )

    async def _run_polling(self, instance: ManagedBotInstance) -> None:
        try:
            await instance.dispatcher.start_polling(
                instance.bot,
                handle_signals=False,
                close_bot_session=False,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            instance.runtime_status = BotRuntimeStatus.ERROR
            instance.last_error = error_msg
            await self._persist_runtime_state(
                instance.bot_id,
                runtime_status=BotRuntimeStatus.ERROR,
                last_error=error_msg,
            )
            logger.warning(
                "bot_polling_failed",
                bot_id=instance.bot_id,
                error_type=type(exc).__name__,
            )

    async def register_and_start_bot(self, bot_record: TelegramBot) -> BotRuntimeSnapshot:
        """Decrypt token, construct isolated Bot+Dispatcher, and start in configured mode."""
        if bot_record.status != BotStatus.ACTIVE.value:
            raise ValidationError("Cannot start an inactive Bot")
        if self._token_cipher is None:
            raise ValidationError("TOKEN_ENCRYPTION_KEY is not configured")

        async with self._lock:
            existing = self._instances.get(bot_record.id)
            if existing is not None and existing.runtime_status == BotRuntimeStatus.RUNNING:
                return BotRuntimeSnapshot(
                    bot_id=existing.bot_id,
                    bot_type=existing.bot_type,
                    runtime_status=existing.runtime_status,
                    last_heartbeat_at=existing.last_heartbeat_at,
                    last_error=existing.last_error,
                )

            plaintext_token = self._token_cipher.decrypt(bot_record.encrypted_token)
            bot_client = self._bot_factory(plaintext_token)
            bot_type = BotType(bot_record.bot_type)
            dispatcher = _build_dispatcher_for_role(
                bot_id=bot_record.id,
                bot_type=bot_type,
                session_factory=self._session_factory,
                redis_client=self._redis_client,
                bot_manager=self,
                token_cipher=self._token_cipher,
                token_verifier=self._token_verifier,
            )
            now = datetime.now(UTC)
            instance = ManagedBotInstance(
                bot_id=bot_record.id,
                telegram_bot_id=bot_record.telegram_bot_id,
                bot_type=bot_type,
                bot_username=bot_record.bot_username,
                webhook_secret=bot_record.webhook_secret,
                bot=bot_client,
                dispatcher=dispatcher,
                runtime_status=BotRuntimeStatus.RUNNING,
                last_heartbeat_at=now,
            )

            try:
                if self._run_mode == "webhook":
                    if self._webhook_base_url:
                        webhook_url = f"{self._webhook_base_url}/webhooks/telegram/{bot_record.id}"
                        await bot_client.set_webhook(
                            url=webhook_url,
                            secret_token=bot_record.webhook_secret,
                        )
                else:
                    instance.polling_task = asyncio.create_task(
                        self._run_polling(instance),
                        name=f"bot-polling-{bot_record.id}",
                    )
            except Exception as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                with suppress(Exception):
                    await bot_client.session.close()
                await self._persist_runtime_state(
                    bot_record.id,
                    runtime_status=BotRuntimeStatus.ERROR,
                    last_error=error_msg,
                )
                logger.warning(
                    "bot_start_failed",
                    bot_id=bot_record.id,
                    bot_type=bot_record.bot_type,
                    error_type=type(exc).__name__,
                )
                raise

            self._instances[bot_record.id] = instance

        await self._persist_runtime_state(
            bot_record.id,
            runtime_status=BotRuntimeStatus.RUNNING,
            last_heartbeat_at=now,
            clear_error=True,
        )
        logger.info(
            "bot_started",
            bot_id=bot_record.id,
            bot_type=bot_record.bot_type,
            run_mode=self._run_mode,
        )
        return BotRuntimeSnapshot(
            bot_id=instance.bot_id,
            bot_type=instance.bot_type,
            runtime_status=instance.runtime_status,
            last_heartbeat_at=instance.last_heartbeat_at,
            last_error=instance.last_error,
        )

    async def stop_bot(self, bot_id: int, *, update_db: bool = True) -> None:
        """Stop a single managed Bot without disturbing other running Bots."""
        async with self._lock:
            instance = self._instances.pop(bot_id, None)

        if instance is not None:
            if instance.polling_task is not None and not instance.polling_task.done():
                instance.polling_task.cancel()
                with suppress(asyncio.CancelledError):
                    await instance.polling_task
            if self._run_mode == "webhook" and self._webhook_base_url:
                with suppress(Exception):
                    await instance.bot.delete_webhook(drop_pending_updates=False)
            with suppress(Exception):
                await instance.bot.session.close()
            instance.runtime_status = BotRuntimeStatus.STOPPED

        if update_db:
            await self._persist_runtime_state(
                bot_id,
                runtime_status=BotRuntimeStatus.STOPPED,
            )
        logger.info("bot_stopped", bot_id=bot_id)

    async def shutdown_all(self) -> None:
        """Gracefully stop all managed Bots during application shutdown."""
        for bot_id in list(self._instances.keys()):
            await self.stop_bot(bot_id, update_db=True)

    async def process_webhook_update(
        self,
        *,
        bot_id: int,
        secret_token: str | None,
        update_payload: dict[str, Any],
    ) -> None:
        """Verify Telegram webhook secret and feed update to the isolated Bot dispatcher."""
        instance = self._instances.get(bot_id)
        if instance is None or instance.runtime_status != BotRuntimeStatus.RUNNING:
            async with self._session_factory() as session:
                bot = await BotRepository(session).get_by_id(bot_id)
                if bot is None:
                    raise NotFoundError(f"Bot {bot_id} not found")
                if not verify_webhook_secret(bot.webhook_secret or "", secret_token):
                    raise PermissionDeniedError("Invalid webhook secret token")
                raise ValidationError(f"Bot {bot_id} is not currently running")

        if not verify_webhook_secret(instance.webhook_secret or "", secret_token):
            raise PermissionDeniedError("Invalid webhook secret token")

        update = Update.model_validate(update_payload, context={"bot": instance.bot})
        await instance.dispatcher.feed_update(instance.bot, update)
        now = datetime.now(UTC)
        instance.last_heartbeat_at = now
        await self._persist_runtime_state(
            bot_id,
            runtime_status=BotRuntimeStatus.RUNNING,
            last_heartbeat_at=now,
            clear_error=True,
        )

    async def notify_user(self, telegram_user_id: int, text: str) -> bool:
        """Send best-effort private notification via running USER_SERVICE or MANAGEMENT Bot."""
        target: ManagedBotInstance | None = None
        for preferred_type in (BotType.USER_SERVICE, BotType.MANAGEMENT):
            for inst in self._instances.values():
                if (
                    inst.bot_type == preferred_type
                    and inst.runtime_status == BotRuntimeStatus.RUNNING
                ):
                    target = inst
                    break
            if target is not None:
                break

        if target is None:
            logger.debug(
                "bot_notify_user_skipped_no_running_bot",
                telegram_user_id=telegram_user_id,
            )
            return False

        try:
            await target.bot.send_message(chat_id=telegram_user_id, text=text)
            return True
        except Exception as exc:
            logger.warning(
                "bot_notify_user_failed",
                bot_id=target.bot_id,
                telegram_user_id=telegram_user_id,
                error_type=type(exc).__name__,
            )
            return False

    async def send_private_offer_message(
        self,
        *,
        telegram_user_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> int | None:
        """Send next-round private offer via USER_SERVICE (fallback MANAGEMENT); return message_id or None."""
        target: ManagedBotInstance | None = None
        for preferred_type in (BotType.USER_SERVICE, BotType.MANAGEMENT):
            for inst in self._instances.values():
                if (
                    inst.bot_type == preferred_type
                    and inst.runtime_status == BotRuntimeStatus.RUNNING
                ):
                    target = inst
                    break
            if target is not None:
                break

        if target is None:
            logger.debug(
                "bot_private_offer_skipped_no_running_bot",
                telegram_user_id=telegram_user_id,
            )
            return None

        try:
            msg = await target.bot.send_message(
                chat_id=telegram_user_id,
                text=text,
                reply_markup=reply_markup,
            )
            return int(msg.message_id)
        except Exception as exc:
            logger.warning(
                "bot_private_offer_failed",
                bot_id=target.bot_id,
                telegram_user_id=telegram_user_id,
                error_type=type(exc).__name__,
            )
            return None

    async def send_group_packet_message(
        self,
        *,
        bot_id: int,
        chat_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> int:
        """Send a red packet message through the specified running group interaction Bot."""
        instance = self._instances.get(bot_id)
        if instance is None or instance.runtime_status != BotRuntimeStatus.RUNNING:
            raise RuntimeError(f"Bot {bot_id} is not running")
        msg = await instance.bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
        )
        return int(msg.message_id)

    async def edit_group_packet_message(
        self,
        *,
        bot_id: int,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> bool:
        """Best-effort edit of an existing group red packet card; never throws."""
        instance = self._instances.get(bot_id)
        if instance is None or instance.runtime_status != BotRuntimeStatus.RUNNING:
            return False
        try:
            await instance.bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=text,
                reply_markup=reply_markup,
            )
            return True
        except Exception as exc:
            logger.warning(
                "bot_edit_packet_message_failed",
                bot_id=bot_id,
                chat_id=chat_id,
                message_id=message_id,
                error_type=type(exc).__name__,
            )
            return False


