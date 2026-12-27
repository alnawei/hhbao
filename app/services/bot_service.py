"""Domain service for dynamic multi-Bot registration, encryption, and lifecycle."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bots.telegram_client import AiogramTokenVerifier, TelegramBotIdentity, TelegramBotVerifier
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.logging import get_logger
from app.core.security import TokenCipher
from app.models.bot import TelegramBot
from app.models.enums import BotRuntimeStatus, BotStatus, BotType
from app.repositories.audit_repository import AuditRepository
from app.repositories.bot_repository import BotRepository
from app.repositories.group_repository import GroupRepository
from app.schemas.bot import BotResponse, BotRuntimeStatusResponse, BotUpdateRequest

if TYPE_CHECKING:
    from app.bots.manager import BotManager

logger = get_logger(__name__)

SINGLETON_BOT_TYPES: tuple[BotType, ...] = (BotType.MANAGEMENT, BotType.USER_SERVICE)


class BotService:
    """Manage Telegram Bots with encrypted tokens, singleton checks, and safety guards."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        token_cipher: TokenCipher | None = None,
        token_verifier: TelegramBotVerifier | None = None,
        bot_manager: BotManager | None = None,
    ) -> None:
        self._session = session
        self._bot_repo = BotRepository(session)
        self._group_repo = GroupRepository(session)
        self._audit_repo = AuditRepository(session)
        self._token_cipher = token_cipher
        self._token_verifier: TelegramBotVerifier = token_verifier or AiogramTokenVerifier()
        self._bot_manager = bot_manager

    def _require_cipher(self) -> TokenCipher:
        if self._token_cipher is None:
            raise ValidationError("TOKEN_ENCRYPTION_KEY is not configured")
        return self._token_cipher

    async def _build_bot_response(self, bot: TelegramBot) -> BotResponse:
        bound_group = await self._group_repo.get_active_by_bot_id(bot.id)
        runtime_status = BotRuntimeStatus(bot.runtime_status)
        if self._bot_manager is not None:
            snapshot = self._bot_manager.get_runtime_snapshot(bot.id)
            if snapshot is not None:
                runtime_status = snapshot.runtime_status
        return BotResponse(
            id=bot.id,
            telegram_bot_id=bot.telegram_bot_id,
            bot_name=bot.bot_name,
            bot_username=bot.bot_username,
            bot_type=BotType(bot.bot_type),
            status=BotStatus(bot.status),
            runtime_status=runtime_status,
            last_heartbeat_at=bot.last_heartbeat_at,
            last_error=bot.last_error,
            bound_group_id=bound_group.id if bound_group is not None else None,
            bound_group_name=bound_group.group_name if bound_group is not None else None,
            created_at=bot.created_at,
            updated_at=bot.updated_at,
        )

    async def resolve_active_admin_user_id(self, telegram_user_id: int) -> int | None:
        """Return internal user ID if telegram_user_id belongs to an active platform admin."""
        return await self._bot_repo.get_active_admin_user_id_by_telegram_id(telegram_user_id)

    async def is_active_admin_user_id(self, user_id: int) -> bool:
        """Return True if internal user_id belongs to an active platform admin."""
        return await self._bot_repo.is_active_admin_user_id(user_id)

    async def verify_token(self, raw_token: str) -> TelegramBotIdentity:
        """Verify a raw Telegram Bot token via the configured verifier."""
        return await self._token_verifier.verify_token(raw_token)

    async def _ensure_can_deactivate(self, bot_id: int) -> None:
        active_groups = await self._bot_repo.count_active_groups_for_bot(bot_id)
        if active_groups > 0:
            raise ConflictError(
                "Cannot deactivate Bot while it is bound to an active group",
                details={"active_groups": active_groups},
            )
        unfinished_packets = await self._bot_repo.count_unfinished_packets_for_bot(bot_id)
        if unfinished_packets > 0:
            raise ConflictError(
                "Cannot deactivate Bot while it has unfinished red packets",
                details={"unfinished_packets": unfinished_packets},
            )
        unfinished_rounds = await self._bot_repo.count_unfinished_rounds_for_bot(bot_id)
        if unfinished_rounds > 0:
            raise ConflictError(
                "Cannot deactivate Bot while it has unfinished gift rounds",
                details={"unfinished_rounds": unfinished_rounds},
            )

    async def register_bot(
        self,
        *,
        bot_type: BotType,
        raw_token: str,
        operator_id: int | None = None,
        auto_start: bool = True,
    ) -> BotResponse:
        cipher = self._require_cipher()
        identity = await self._token_verifier.verify_token(raw_token)

        existing_same_tg = await self._bot_repo.get_by_telegram_bot_id(identity.telegram_bot_id)
        if existing_same_tg is not None:
            raise ConflictError(
                f"Bot with telegram_bot_id {identity.telegram_bot_id} is already registered",
                details={"bot_id": existing_same_tg.id},
            )

        if bot_type in SINGLETON_BOT_TYPES:
            existing_singleton = await self._bot_repo.get_active_by_type(bot_type)
            if existing_singleton is not None:
                raise ConflictError(
                    f"An active {bot_type.value} Bot already exists",
                    details={"existing_bot_id": existing_singleton.id},
                )

        encrypted_token = cipher.encrypt(raw_token)
        webhook_secret = secrets.token_urlsafe(32)

        try:
            bot = await self._bot_repo.create(
                telegram_bot_id=identity.telegram_bot_id,
                bot_name=identity.bot_name,
                bot_username=identity.bot_username,
                bot_type=bot_type,
                encrypted_token=encrypted_token,
                webhook_secret=webhook_secret,
            )
            await self._audit_repo.record(
                action_type="BOT_REGISTER",
                target_type="telegram_bot",
                target_id=bot.id,
                operator_id=operator_id,
                after_data={
                    "telegram_bot_id": bot.telegram_bot_id,
                    "bot_name": bot.bot_name,
                    "bot_username": bot.bot_username,
                    "bot_type": bot.bot_type,
                    "status": bot.status,
                },
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("Bot registration violated uniqueness constraint") from exc

        await self._session.refresh(bot)

        if auto_start and self._bot_manager is not None:
            await self._bot_manager.register_and_start_bot(bot)
            await self._session.refresh(bot)

        logger.info(
            "bot_registered",
            bot_id=bot.id,
            bot_type=bot.bot_type,
            bot_username=bot.bot_username,
            auto_started=bool(auto_start and self._bot_manager is not None),
        )
        return await self._build_bot_response(bot)

    async def list_bots(
        self,
        *,
        bot_type: BotType | None = None,
        status: BotStatus | None = None,
    ) -> list[BotResponse]:
        bots = await self._bot_repo.list_bots(bot_type=bot_type, status=status)
        return [await self._build_bot_response(bot) for bot in bots]

    async def get_bot(self, bot_id: int) -> BotResponse:
        bot = await self._bot_repo.get_by_id(bot_id)
        if bot is None:
            raise NotFoundError(f"Bot {bot_id} not found")
        return await self._build_bot_response(bot)

    async def update_bot(
        self,
        *,
        bot_id: int,
        payload: BotUpdateRequest,
        operator_id: int | None = None,
    ) -> BotResponse:
        bot = await self._bot_repo.get_by_id_for_update(bot_id)
        if bot is None:
            raise NotFoundError(f"Bot {bot_id} not found")

        before_data = {
            "bot_name": bot.bot_name,
            "bot_username": bot.bot_username,
            "status": bot.status,
            "token_rotated": False,
        }
        token_rotated = False

        if payload.token is not None:
            cipher = self._require_cipher()
            identity = await self._token_verifier.verify_token(payload.token)
            if identity.telegram_bot_id != bot.telegram_bot_id:
                raise ValidationError("Replacement token does not belong to the same Telegram Bot")
            bot.encrypted_token = cipher.encrypt(payload.token)
            bot.bot_name = identity.bot_name
            bot.bot_username = identity.bot_username
            token_rotated = True

        if payload.bot_name is not None:
            bot.bot_name = payload.bot_name

        target_status = payload.status
        if target_status == BotStatus.INACTIVE and bot.status == BotStatus.ACTIVE.value:
            await self._ensure_can_deactivate(bot.id)
            bot.status = BotStatus.INACTIVE.value
            bot.runtime_status = BotRuntimeStatus.STOPPED.value
        elif target_status == BotStatus.ACTIVE and bot.status == BotStatus.INACTIVE.value:
            bot_type = BotType(bot.bot_type)
            if bot_type in SINGLETON_BOT_TYPES:
                existing_singleton = await self._bot_repo.get_active_by_type(bot_type)
                if existing_singleton is not None and existing_singleton.id != bot.id:
                    raise ConflictError(f"Another active {bot_type.value} Bot already exists")
            bot.status = BotStatus.ACTIVE.value

        try:
            await self._session.flush()
            await self._audit_repo.record(
                action_type="BOT_UPDATE",
                target_type="telegram_bot",
                target_id=bot.id,
                operator_id=operator_id,
                before_data=before_data,
                after_data={
                    "bot_name": bot.bot_name,
                    "bot_username": bot.bot_username,
                    "status": bot.status,
                    "token_rotated": token_rotated,
                },
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("Bot update violated uniqueness constraint") from exc

        await self._session.refresh(bot)

        if self._bot_manager is not None:
            if bot.status == BotStatus.INACTIVE.value:
                await self._bot_manager.stop_bot(bot.id, update_db=True)
            elif token_rotated and self._bot_manager.is_running(bot.id):
                await self._bot_manager.stop_bot(bot.id, update_db=False)
                await self._bot_manager.register_and_start_bot(bot)
            await self._session.refresh(bot)

        return await self._build_bot_response(bot)

    async def start_bot(self, bot_id: int) -> BotRuntimeStatusResponse:
        bot = await self._bot_repo.get_by_id(bot_id)
        if bot is None:
            raise NotFoundError(f"Bot {bot_id} not found")
        if bot.status != BotStatus.ACTIVE.value:
            raise ConflictError("Inactive Bot cannot be started")
        if self._bot_manager is None:
            raise ValidationError("BotManager is not initialized")
        await self._bot_manager.register_and_start_bot(bot)
        await self._session.refresh(bot)
        return await self.get_runtime_status(bot.id)

    async def stop_bot(self, bot_id: int) -> BotRuntimeStatusResponse:
        bot = await self._bot_repo.get_by_id(bot_id)
        if bot is None:
            raise NotFoundError(f"Bot {bot_id} not found")
        if self._bot_manager is None:
            raise ValidationError("BotManager is not initialized")
        await self._bot_manager.stop_bot(bot.id, update_db=True)
        await self._session.refresh(bot)
        return await self.get_runtime_status(bot.id)

    async def deactivate_bot(self, *, bot_id: int, operator_id: int | None = None) -> BotResponse:
        """Soft-deactivate a Bot after verifying zero active groups or unfinished business."""
        bot = await self._bot_repo.get_by_id_for_update(bot_id)
        if bot is None:
            raise NotFoundError(f"Bot {bot_id} not found")
        if bot.status == BotStatus.INACTIVE.value:
            return await self._build_bot_response(bot)

        await self._ensure_can_deactivate(bot.id)
        before_data = {"status": bot.status, "runtime_status": bot.runtime_status}
        bot.status = BotStatus.INACTIVE.value
        bot.runtime_status = BotRuntimeStatus.STOPPED.value
        await self._session.flush()
        await self._audit_repo.record(
            action_type="BOT_DEACTIVATE",
            target_type="telegram_bot",
            target_id=bot.id,
            operator_id=operator_id,
            before_data=before_data,
            after_data={"status": bot.status, "runtime_status": bot.runtime_status},
        )
        await self._session.commit()
        await self._session.refresh(bot)

        if self._bot_manager is not None:
            await self._bot_manager.stop_bot(bot.id, update_db=True)
            await self._session.refresh(bot)

        logger.info("bot_deactivated", bot_id=bot.id, bot_type=bot.bot_type)
        return await self._build_bot_response(bot)

    async def get_runtime_status(self, bot_id: int) -> BotRuntimeStatusResponse:
        bot = await self._bot_repo.get_by_id(bot_id)
        if bot is None:
            raise NotFoundError(f"Bot {bot_id} not found")
        snapshot = self._bot_manager.get_runtime_snapshot(bot.id) if self._bot_manager else None
        run_mode = self._bot_manager.run_mode if self._bot_manager else "stopped"
        return BotRuntimeStatusResponse(
            bot_id=bot.id,
            telegram_bot_id=bot.telegram_bot_id,
            bot_type=BotType(bot.bot_type),
            bot_username=bot.bot_username,
            status=BotStatus(bot.status),
            runtime_status=snapshot.runtime_status if snapshot else BotRuntimeStatus(bot.runtime_status),
            run_mode=run_mode,
            is_registered=snapshot is not None,
            last_heartbeat_at=snapshot.last_heartbeat_at if snapshot else bot.last_heartbeat_at,
            last_error=snapshot.last_error if snapshot else bot.last_error,
        )
