"""Telegram Bot token verification protocol and aiogram 3 implementation."""

from dataclasses import dataclass
from typing import Protocol

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError

from app.core.exceptions import ValidationError
from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class TelegramBotIdentity:
    """Verified Telegram Bot identity returned by getMe."""

    telegram_bot_id: int
    bot_name: str
    bot_username: str


class TelegramBotVerifier(Protocol):
    """Protocol abstracting Telegram getMe token verification for testability."""

    async def verify_token(self, raw_token: str) -> TelegramBotIdentity:
        """Verify a raw Bot token and return its canonical Telegram identity."""


class AiogramTokenVerifier:
    """Verify Bot tokens via aiogram 3 getMe without logging plaintext tokens."""

    async def verify_token(self, raw_token: str) -> TelegramBotIdentity:
        token = raw_token.strip()
        if not token or ":" not in token:
            raise ValidationError("Invalid Telegram Bot token format")

        try:
            bot = Bot(token=token)
        except Exception as exc:
            raise ValidationError("Invalid Telegram Bot token format") from exc

        try:
            me = await bot.get_me()
        except TelegramUnauthorizedError as exc:
            logger.warning("telegram_token_unauthorized")
            raise ValidationError("Telegram Bot token was rejected as unauthorized") from exc
        except TelegramAPIError as exc:
            logger.warning("telegram_token_verify_failed", error_type=type(exc).__name__)
            raise ValidationError("Failed to verify Telegram Bot token with Telegram API") from exc
        finally:
            await bot.session.close()

        return TelegramBotIdentity(
            telegram_bot_id=me.id,
            bot_name=me.first_name,
            bot_username=me.username or "",
        )
