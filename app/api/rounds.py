"""REST API endpoints for gift rounds, best candidates, 18 events, lock, confirm/decline, and expire."""

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    get_round_service,
    get_user_service,
    require_api_key,
    require_idempotency_key,
    require_operator_id,
    require_telegram_user_id,
    resolve_actor_user_id,
)
from app.models.enums import NextRoundStatus, RoundStatus
from app.schemas.round import (
    NextRoundConfirmRequest,
    NextRoundConfirmResponse,
    NextRoundDeclineResponse,
    RoundBestCandidateResponse,
    RoundDetailResponse,
    RoundEventListResponse,
    RoundExpireResponse,
    RoundListResponse,
)
from app.services.round_service import RoundService
from app.services.user_service import UserService
from app.utils.decimal_utils import parse_boundary_amount

router = APIRouter(
    prefix="/api/v1/rounds",
    tags=["rounds"],
    dependencies=[Depends(require_api_key)],
)


@router.get("", response_model=RoundListResponse)
async def list_rounds(
    group_id: int | None = Query(default=None, gt=0),
    round_status: RoundStatus | None = Query(default=None),
    next_round_status: NextRoundStatus | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    round_service: RoundService = Depends(get_round_service),
) -> RoundListResponse:
    return await round_service.list_rounds(
        group_id=group_id,
        round_status=round_status,
        next_round_status=next_round_status,
        page=page,
        page_size=page_size,
    )


@router.get("/{round_id}", response_model=RoundDetailResponse)
async def get_round(
    round_id: int,
    round_service: RoundService = Depends(get_round_service),
) -> RoundDetailResponse:
    return await round_service.get_round(round_id)


@router.get("/{round_id}/best-candidate", response_model=RoundBestCandidateResponse)
async def get_best_candidate(
    round_id: int,
    round_service: RoundService = Depends(get_round_service),
) -> RoundBestCandidateResponse:
    return await round_service.get_best_candidate(round_id)


@router.get("/{round_id}/events", response_model=RoundEventListResponse)
async def list_round_events(
    round_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    round_service: RoundService = Depends(get_round_service),
) -> RoundEventListResponse:
    return await round_service.list_events(round_id, page=page, page_size=page_size)


@router.post("/{round_id}/lock", response_model=RoundDetailResponse)
async def early_lock_round(
    round_id: int,
    actor_user_id: int = Depends(resolve_actor_user_id),
    round_service: RoundService = Depends(get_round_service),
) -> RoundDetailResponse:
    return await round_service.early_lock_round(
        round_id=round_id,
        actor_user_id=actor_user_id,
        source_info={"channel": "rest_api"},
    )


@router.post("/{round_id}/next-round/confirm", response_model=NextRoundConfirmResponse)
async def confirm_next_round(
    round_id: int,
    payload: NextRoundConfirmRequest,
    telegram_user_id: int = Depends(require_telegram_user_id),
    idempotency_key: str = Depends(require_idempotency_key),
    user_service: UserService = Depends(get_user_service),
    round_service: RoundService = Depends(get_round_service),
) -> NextRoundConfirmResponse:
    detail = await user_service.get_user_detail_by_telegram_id(telegram_user_id)
    parsed_amount = (
        parse_boundary_amount(payload.total_amount, field_name="total_amount")
        if payload.total_amount is not None
        else None
    )
    return await round_service.confirm_next_round(
        round_id=round_id,
        actor_user_id=detail.id,
        requested_amount=parsed_amount,
        total_count=payload.total_count,
        expire_minutes=payload.expire_minutes,
        idempotency_key=idempotency_key,
        auto_publish=payload.auto_publish,
        source_info={"channel": "rest_api"},
    )


@router.post("/{round_id}/next-round/decline", response_model=NextRoundDeclineResponse)
async def decline_next_round(
    round_id: int,
    telegram_user_id: int = Depends(require_telegram_user_id),
    user_service: UserService = Depends(get_user_service),
    round_service: RoundService = Depends(get_round_service),
) -> NextRoundDeclineResponse:
    detail = await user_service.get_user_detail_by_telegram_id(telegram_user_id)
    return await round_service.decline_next_round(
        round_id=round_id,
        actor_user_id=detail.id,
        is_timeout=False,
    )


@router.post("/{round_id}/expire", response_model=RoundExpireResponse)
async def expire_round(
    round_id: int,
    _operator_id: int = Depends(require_operator_id),
    round_service: RoundService = Depends(get_round_service),
) -> RoundExpireResponse:
    return await round_service.expire_round(round_id)
