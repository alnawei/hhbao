"""Telegram webhook ingress verifying X-Telegram-Bot-Api-Secret-Token per Bot."""

from typing import Any

from fastapi import APIRouter, Depends, Header

from app.api.deps import get_bot_manager
from app.bots.manager import BotManager

router = APIRouter(prefix="/webhooks/telegram", tags=["webhooks"])


@router.post("/{bot_id}")
async def telegram_webhook(
    bot_id: int,
    update_payload: dict[str, Any],
    x_telegram_bot_api_secret_token: str | None = Header(
        default=None, alias="X-Telegram-Bot-Api-Secret-Token"
    ),
    bot_manager: BotManager = Depends(get_bot_manager),
) -> dict[str, bool]:
    await bot_manager.process_webhook_update(
        bot_id=bot_id,
        secret_token=x_telegram_bot_api_secret_token,
        update_payload=update_payload,
    )
    return {"ok": True}
