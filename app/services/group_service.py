"""Domain service for Telegram group lifecycle, 1:1 Bot binding, and business configs."""

from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.models.bot import GroupBotConfig, TelegramBot, TelegramGroup
from app.models.enums import BotStatus, BotType, GroupStatus
from app.repositories.audit_repository import AuditRepository
from app.repositories.bot_repository import BotRepository
from app.repositories.group_repository import GroupRepository
from app.schemas.group import GroupConfigResponse, GroupConfigUpdateRequest, GroupResponse


def _serialize_config(config: GroupBotConfig) -> dict[str, Any]:
    return {
        "min_packet_amount": str(config.min_packet_amount),
        "max_packet_amount": str(config.max_packet_amount),
        "default_packet_count": config.default_packet_count,
        "min_packet_count": config.min_packet_count,
        "max_packet_count": config.max_packet_count,
        "default_expire_minutes": config.default_expire_minutes,
        "min_expire_minutes": config.min_expire_minutes,
        "max_expire_minutes": config.max_expire_minutes,
        "participation_balance_threshold": str(config.participation_balance_threshold),
        "enable_normal_packet": config.enable_normal_packet,
        "enable_welfare_packet": config.enable_welfare_packet,
        "enable_scheduled": config.enable_scheduled,
        "enable_best_claimant": config.enable_best_claimant,
        "enable_gift_round": config.enable_gift_round,
        "config_version": config.config_version,
    }


class GroupService:
    """Manage Telegram groups, strict 1:1 Bot bindings, and versioned business configs."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._group_repo = GroupRepository(session)
        self._bot_repo = BotRepository(session)
        self._audit_repo = AuditRepository(session)

    async def _build_group_response(self, group: TelegramGroup) -> GroupResponse:
        bot_username: str | None = None
        if group.interaction_bot_id is not None:
            bot = await self._bot_repo.get_by_id(group.interaction_bot_id)
            bot_username = bot.bot_username if bot is not None else None
        config = await self._group_repo.get_config_by_group_id(group.id)
        return GroupResponse(
            id=group.id,
            telegram_chat_id=group.telegram_chat_id,
            group_name=group.group_name,
            interaction_bot_id=group.interaction_bot_id,
            interaction_bot_username=bot_username,
            status=GroupStatus(group.status),
            config_version=config.config_version if config is not None else 1,
            created_at=group.created_at,
            updated_at=group.updated_at,
        )

    async def _validate_bot_for_binding(
        self, bot_id: int, *, exclude_group_id: int | None = None
    ) -> TelegramBot:
        bot = await self._bot_repo.get_by_id_for_update(bot_id)
        if bot is None:
            raise NotFoundError(f"Bot {bot_id} not found")
        if bot.bot_type != BotType.GROUP_INTERACTION.value:
            raise ValidationError("Only GROUP_INTERACTION Bots can be bound to a group")
        if bot.status != BotStatus.ACTIVE.value:
            raise ConflictError("Inactive Bot cannot be bound to a group")

        existing_group = await self._group_repo.get_active_by_bot_id(bot.id)
        if existing_group is not None and existing_group.id != exclude_group_id:
            raise ConflictError(
                "Group interaction Bot is already bound to another active group",
                details={"bound_group_id": existing_group.id},
            )
        return bot

    async def create_group(
        self,
        *,
        telegram_chat_id: int,
        group_name: str,
        interaction_bot_id: int | None = None,
        operator_id: int | None = None,
    ) -> GroupResponse:
        existing = await self._group_repo.get_by_chat_id(telegram_chat_id)
        if existing is not None:
            raise ConflictError(
                f"Group with telegram_chat_id {telegram_chat_id} already exists",
                details={"group_id": existing.id},
            )

        if interaction_bot_id is not None:
            await self._validate_bot_for_binding(interaction_bot_id)

        try:
            group = await self._group_repo.create(
                telegram_chat_id=telegram_chat_id,
                group_name=group_name,
                interaction_bot_id=interaction_bot_id,
            )
            config = await self._group_repo.create_default_config(group.id)
            await self._audit_repo.record(
                action_type="GROUP_CREATE",
                target_type="telegram_group",
                target_id=group.id,
                operator_id=operator_id,
                after_data={
                    "telegram_chat_id": group.telegram_chat_id,
                    "group_name": group.group_name,
                    "interaction_bot_id": group.interaction_bot_id,
                    "config_version": config.config_version,
                },
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("Group creation violated uniqueness constraint") from exc

        await self._session.refresh(group)
        return await self._build_group_response(group)

    async def list_groups(self, *, status: GroupStatus | None = None) -> list[GroupResponse]:
        groups = await self._group_repo.list_groups(status=status)
        return [await self._build_group_response(group) for group in groups]

    async def get_group(self, group_id: int) -> GroupResponse:
        group = await self._group_repo.get_by_id(group_id)
        if group is None:
            raise NotFoundError(f"Group {group_id} not found")
        return await self._build_group_response(group)

    async def bind_interaction_bot(
        self,
        *,
        group_id: int,
        bot_id: int,
        operator_id: int | None = None,
    ) -> GroupResponse:
        group = await self._group_repo.get_by_id_for_update(group_id)
        if group is None:
            raise NotFoundError(f"Group {group_id} not found")
        if group.status != GroupStatus.ACTIVE.value:
            raise ConflictError("Cannot bind a Bot to an inactive group")

        if group.interaction_bot_id is not None:
            if group.interaction_bot_id == bot_id:
                return await self._build_group_response(group)
            raise ConflictError(
                "Group is already bound to another interaction Bot; unbind it first",
                details={"current_interaction_bot_id": group.interaction_bot_id},
            )

        await self._validate_bot_for_binding(bot_id, exclude_group_id=group.id)
        before_data = {"interaction_bot_id": group.interaction_bot_id}
        group.interaction_bot_id = bot_id

        try:
            await self._session.flush()
            await self._audit_repo.record(
                action_type="BOT_BIND_GROUP",
                target_type="telegram_group",
                target_id=group.id,
                operator_id=operator_id,
                before_data=before_data,
                after_data={"interaction_bot_id": bot_id},
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConflictError("Bot binding violated 1:1 active binding constraint") from exc

        await self._session.refresh(group)
        return await self._build_group_response(group)

    async def unbind_interaction_bot(
        self,
        *,
        group_id: int,
        operator_id: int | None = None,
    ) -> GroupResponse:
        group = await self._group_repo.get_by_id_for_update(group_id)
        if group is None:
            raise NotFoundError(f"Group {group_id} not found")
        if group.interaction_bot_id is None:
            raise ConflictError("Group does not currently have a bound interaction Bot")

        unfinished_packets = await self._group_repo.count_unfinished_packets_for_group(group.id)
        if unfinished_packets > 0:
            raise ConflictError(
                "Cannot unbind Bot while group has unfinished red packets",
                details={"unfinished_packets": unfinished_packets},
            )

        unfinished_rounds = await self._group_repo.count_unfinished_rounds_for_group(group.id)
        if unfinished_rounds > 0:
            raise ConflictError(
                "Cannot unbind Bot while group has unfinished gift rounds",
                details={"unfinished_rounds": unfinished_rounds},
            )

        before_data = {"interaction_bot_id": group.interaction_bot_id}
        group.interaction_bot_id = None
        await self._session.flush()
        await self._audit_repo.record(
            action_type="BOT_UNBIND_GROUP",
            target_type="telegram_group",
            target_id=group.id,
            operator_id=operator_id,
            before_data=before_data,
            after_data={"interaction_bot_id": None},
        )
        await self._session.commit()
        await self._session.refresh(group)
        return await self._build_group_response(group)

    async def verify_bot_group_binding(self, bot_id: int, telegram_chat_id: int) -> TelegramGroup:
        """Verify that an active interaction Bot is authorized for the given Telegram chat."""
        bot = await self._bot_repo.get_by_id(bot_id)
        if (
            bot is None
            or bot.status != BotStatus.ACTIVE.value
            or bot.bot_type != BotType.GROUP_INTERACTION.value
        ):
            raise PermissionDeniedError("Bot is not an active group interaction Bot")

        group = await self._group_repo.get_by_chat_id(telegram_chat_id)
        if (
            group is None
            or group.status != GroupStatus.ACTIVE.value
            or group.interaction_bot_id != bot.id
        ):
            raise PermissionDeniedError(
                "Bot is not authorized for this Telegram group",
                details={"bot_id": bot_id, "telegram_chat_id": telegram_chat_id},
            )
        return group

    async def get_group_config(self, group_id: int) -> GroupConfigResponse:
        group = await self._group_repo.get_by_id(group_id)
        if group is None:
            raise NotFoundError(f"Group {group_id} not found")
        config = await self._group_repo.get_config_by_group_id(group_id)
        if config is None:
            raise NotFoundError(f"Configuration for group {group_id} not found")
        return GroupConfigResponse.model_validate(config)

    async def update_group_config(
        self,
        *,
        group_id: int,
        payload: GroupConfigUpdateRequest,
        operator_id: int | None = None,
    ) -> GroupConfigResponse:
        group = await self._group_repo.get_by_id(group_id)
        if group is None:
            raise NotFoundError(f"Group {group_id} not found")

        config = await self._group_repo.get_config_by_group_id_for_update(group_id)
        if config is None:
            raise NotFoundError(f"Configuration for group {group_id} not found")

        updates = payload.model_dump(exclude_unset=True)
        if not updates:
            return GroupConfigResponse.model_validate(config)

        before_data = _serialize_config(config)

        min_amount = Decimal(updates.get("min_packet_amount", config.min_packet_amount))
        max_amount = Decimal(updates.get("max_packet_amount", config.max_packet_amount))
        min_count = int(updates.get("min_packet_count", config.min_packet_count))
        max_count = int(updates.get("max_packet_count", config.max_packet_count))
        default_count = int(updates.get("default_packet_count", config.default_packet_count))
        min_expire = int(updates.get("min_expire_minutes", config.min_expire_minutes))
        max_expire = int(updates.get("max_expire_minutes", config.max_expire_minutes))
        default_expire = int(updates.get("default_expire_minutes", config.default_expire_minutes))
        threshold = Decimal(
            updates.get("participation_balance_threshold", config.participation_balance_threshold)
        )

        if min_amount <= 0 or min_amount > max_amount:
            raise ValidationError("min_packet_amount must be > 0 and <= max_packet_amount")
        if min_count < 1 or min_count > max_count:
            raise ValidationError("min_packet_count must be >= 1 and <= max_packet_count")
        if not (min_count <= default_count <= max_count):
            raise ValidationError("default_packet_count must be between min and max packet count")
        if not (1 <= min_expire <= default_expire <= max_expire <= 1440):
            raise ValidationError(
                "Expiry minutes must satisfy 1 <= min <= default <= max <= 1440"
            )
        if threshold < 0:
            raise ValidationError("participation_balance_threshold must be >= 0")

        for field_name, value in updates.items():
            setattr(config, field_name, value)
        config.config_version += 1

        await self._session.flush()
        await self._audit_repo.record(
            action_type="GROUP_CONFIG_UPDATE",
            target_type="group_bot_config",
            target_id=config.id,
            operator_id=operator_id,
            before_data=before_data,
            after_data=_serialize_config(config),
        )
        await self._session.commit()
        await self._session.refresh(config)
        return GroupConfigResponse.model_validate(config)
