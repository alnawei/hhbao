"""REST API endpoints for dynamic multi-Bot management (/api/v1/bots)."""

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import get_bot_service, get_optional_operator_id, require_api_key
from app.models.enums import BotStatus, BotType
from app.schemas.bot import (
    BotRegisterRequest,
    BotResponse,
    BotRuntimeStatusResponse,
    BotUpdateRequest,
)
from app.services.bot_service import BotService

router = APIRouter(
    prefix="/api/v1/bots",
    tags=["bots"],
    dependencies=[Depends(require_api_key)],
)


@router.get("", response_model=list[BotResponse])
async def list_bots(
    bot_type: BotType | None = Query(default=None),
    bot_status: BotStatus | None = Query(default=None, alias="status"),
    bot_service: BotService = Depends(get_bot_service),
) -> list[BotResponse]:
    return await bot_service.list_bots(bot_type=bot_type, status=bot_status)


@router.post("", response_model=BotResponse, status_code=status.HTTP_201_CREATED)
async def register_bot(
    payload: BotRegisterRequest,
    operator_id: int | None = Depends(get_optional_operator_id),
    bot_service: BotService = Depends(get_bot_service),
) -> BotResponse:
    return await bot_service.register_bot(
        bot_type=payload.bot_type,
        raw_token=payload.token,
        operator_id=operator_id,
        auto_start=payload.auto_start,
    )


@router.get("/{bot_id}", response_model=BotResponse)
async def get_bot(
    bot_id: int,
    bot_service: BotService = Depends(get_bot_service),
) -> BotResponse:
    return await bot_service.get_bot(bot_id)


@router.patch("/{bot_id}", response_model=BotResponse)
async def update_bot(
    bot_id: int,
    payload: BotUpdateRequest,
    operator_id: int | None = Depends(get_optional_operator_id),
    bot_service: BotService = Depends(get_bot_service),
) -> BotResponse:
    return await bot_service.update_bot(
        bot_id=bot_id,
        payload=payload,
        operator_id=operator_id,
    )


@router.delete("/{bot_id}", response_model=BotResponse)
async def deactivate_bot(
    bot_id: int,
    operator_id: int | None = Depends(get_optional_operator_id),
    bot_service: BotService = Depends(get_bot_service),
) -> BotResponse:
    return await bot_service.deactivate_bot(bot_id=bot_id, operator_id=operator_id)


@router.post("/{bot_id}/start", response_model=BotRuntimeStatusResponse)
async def start_bot(
    bot_id: int,
    bot_service: BotService = Depends(get_bot_service),
) -> BotRuntimeStatusResponse:
    return await bot_service.start_bot(bot_id)


@router.post("/{bot_id}/stop", response_model=BotRuntimeStatusResponse)
async def stop_bot(
    bot_id: int,
    bot_service: BotService = Depends(get_bot_service),
) -> BotRuntimeStatusResponse:
    return await bot_service.stop_bot(bot_id)


@router.get("/{bot_id}/runtime", response_model=BotRuntimeStatusResponse)
async def get_bot_runtime(
    bot_id: int,
    bot_service: BotService = Depends(get_bot_service),
) -> BotRuntimeStatusResponse:
    return await bot_service.get_runtime_status(bot_id)
