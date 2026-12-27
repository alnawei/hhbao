"""REST API endpoints for unified users, read-only personal center, and freeze/unfreeze."""

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    get_point_service,
    get_user_service,
    require_api_key,
    require_operator_id,
    require_telegram_user_id,
)
from app.models.enums import UserStatus
from app.schemas.point import PointTransactionListResponse, TransactionCategory
from app.schemas.user import (
    PointAccountSummary,
    UserDetailResponse,
    UserFreezeRequest,
    UserIdentifyRequest,
    UserIdentifyResponse,
    UserListResponse,
    UserPacketsResponse,
    UserRoundsResponse,
    UserStatsResponse,
    UserUnfreezeRequest,
)
from app.services.point_service import PointService
from app.services.user_service import UserService

router = APIRouter(
    prefix="/api/v1/users",
    tags=["users"],
    dependencies=[Depends(require_api_key)],
)


# ------------------------------------------------------------------ #
# Self-Service Read-Only Endpoints (frozen users allowed; no mutation)
# ------------------------------------------------------------------ #
@router.get("/me", response_model=UserDetailResponse)
async def get_me(
    telegram_user_id: int = Depends(require_telegram_user_id),
    user_service: UserService = Depends(get_user_service),
) -> UserDetailResponse:
    return await user_service.get_user_detail_by_telegram_id(telegram_user_id)


@router.get("/me/points", response_model=PointAccountSummary)
async def get_my_points(
    telegram_user_id: int = Depends(require_telegram_user_id),
    user_service: UserService = Depends(get_user_service),
    point_service: PointService = Depends(get_point_service),
) -> PointAccountSummary:
    detail = await user_service.get_user_detail_by_telegram_id(telegram_user_id)
    return await point_service.get_account_summary(detail.id)


@router.get("/me/transactions", response_model=PointTransactionListResponse)
async def get_my_transactions(
    category: TransactionCategory = Query(default=TransactionCategory.ALL),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    telegram_user_id: int = Depends(require_telegram_user_id),
    user_service: UserService = Depends(get_user_service),
    point_service: PointService = Depends(get_point_service),
) -> PointTransactionListResponse:
    detail = await user_service.get_user_detail_by_telegram_id(telegram_user_id)
    return await point_service.list_transactions(
        detail.id,
        category=category,
        page=page,
        page_size=page_size,
    )


@router.get("/me/packets", response_model=UserPacketsResponse)
async def get_my_packets(
    direction: str = Query(default="ALL"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    telegram_user_id: int = Depends(require_telegram_user_id),
    user_service: UserService = Depends(get_user_service),
) -> UserPacketsResponse:
    detail = await user_service.get_user_detail_by_telegram_id(telegram_user_id)
    return await user_service.list_user_packets(
        detail.id,
        direction=direction,
        page=page,
        page_size=page_size,
    )


@router.get("/me/rounds", response_model=UserRoundsResponse)
async def get_my_rounds(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    telegram_user_id: int = Depends(require_telegram_user_id),
    user_service: UserService = Depends(get_user_service),
) -> UserRoundsResponse:
    detail = await user_service.get_user_detail_by_telegram_id(telegram_user_id)
    return await user_service.list_user_rounds(
        detail.id,
        page=page,
        page_size=page_size,
    )


# ------------------------------------------------------------------ #
# Service Identification & Admin User Management Endpoints
# ------------------------------------------------------------------ #
@router.post("/identify", response_model=UserIdentifyResponse)
async def identify_user(
    payload: UserIdentifyRequest,
    user_service: UserService = Depends(get_user_service),
) -> UserIdentifyResponse:
    detail, created = await user_service.identify_user_detail(
        telegram_user_id=payload.telegram_user_id,
        username=payload.username,
        first_name=payload.first_name,
        last_name=payload.last_name,
        avatar_file_id=payload.avatar_file_id,
        bot_id=payload.bot_id,
        group_id=payload.group_id,
        action_name=payload.action_name,
    )
    return UserIdentifyResponse(created=created, user=detail)


@router.get("", response_model=UserListResponse)
async def list_or_search_users(
    q: str | None = Query(default=None),
    user_status: UserStatus | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    _operator_id: int = Depends(require_operator_id),
    user_service: UserService = Depends(get_user_service),
) -> UserListResponse:
    return await user_service.search_users(
        query=q,
        status=user_status,
        page=page,
        page_size=page_size,
    )


@router.get("/stats", response_model=UserStatsResponse)
async def get_user_stats(
    _operator_id: int = Depends(require_operator_id),
    user_service: UserService = Depends(get_user_service),
) -> UserStatsResponse:
    return await user_service.get_user_statistics()


@router.get("/{user_id}", response_model=UserDetailResponse)
async def get_user_detail(
    user_id: int,
    _operator_id: int = Depends(require_operator_id),
    user_service: UserService = Depends(get_user_service),
) -> UserDetailResponse:
    return await user_service.get_user_detail(user_id)


@router.post("/{user_id}/freeze", response_model=UserDetailResponse)
async def freeze_user(
    user_id: int,
    payload: UserFreezeRequest,
    operator_id: int = Depends(require_operator_id),
    user_service: UserService = Depends(get_user_service),
) -> UserDetailResponse:
    return await user_service.freeze_user(
        user_id=user_id,
        operator_id=operator_id,
        reason=payload.reason,
        source_info={"channel": "rest_api"},
    )


@router.post("/{user_id}/unfreeze", response_model=UserDetailResponse)
async def unfreeze_user(
    user_id: int,
    payload: UserUnfreezeRequest,
    operator_id: int = Depends(require_operator_id),
    user_service: UserService = Depends(get_user_service),
) -> UserDetailResponse:
    return await user_service.unfreeze_user(
        user_id=user_id,
        operator_id=operator_id,
        reason=payload.reason,
        source_info={"channel": "rest_api"},
    )
