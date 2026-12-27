"""REST API endpoints for red packet creation, listing, claiming, cancel, publish, and expire."""

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import (
    get_claim_service,
    get_packet_service,
    get_user_service,
    require_api_key,
    require_idempotency_key,
    require_operator_id,
    require_telegram_user_id,
    resolve_actor_user_id,
)
from app.models.enums import PacketStatus, PacketType
from app.schemas.packet import (
    PacketCancelResponse,
    PacketClaimListResponse,
    PacketClaimResponse,
    PacketCreateRequest,
    PacketDetailResponse,
    PacketExpireResponse,
    PacketListResponse,
)
from app.services.claim_service import ClaimService
from app.services.packet_service import PacketService
from app.services.user_service import UserService
from app.utils.decimal_utils import parse_boundary_amount

router = APIRouter(
    prefix="/api/v1/packets",
    tags=["packets"],
    dependencies=[Depends(require_api_key)],
)


@router.post("", response_model=PacketDetailResponse, status_code=status.HTTP_201_CREATED)
async def create_packet(
    payload: PacketCreateRequest,
    actor_user_id: int = Depends(resolve_actor_user_id),
    idempotency_key: str = Depends(require_idempotency_key),
    packet_service: PacketService = Depends(get_packet_service),
) -> PacketDetailResponse:
    parsed_points = parse_boundary_amount(payload.total_points, field_name="total_points")
    return await packet_service.create_packet(
        creator_user_id=actor_user_id,
        group_id=payload.group_id,
        packet_type=payload.packet_type,
        total_points=parsed_points,
        total_count=payload.total_count,
        expire_minutes=payload.expire_minutes,
        scheduled_at=payload.scheduled_at,
        idempotency_key=idempotency_key,
        auto_publish=payload.auto_publish,
        source_info={"channel": "rest_api"},
    )


@router.get("", response_model=PacketListResponse)
async def list_packets(
    group_id: int | None = Query(default=None, gt=0),
    packet_status: PacketStatus | None = Query(default=None, alias="status"),
    packet_type: PacketType | None = Query(default=None),
    active_only: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    packet_service: PacketService = Depends(get_packet_service),
) -> PacketListResponse:
    return await packet_service.list_packets(
        group_id=group_id,
        status=packet_status,
        packet_type=packet_type,
        active_only=active_only,
        page=page,
        page_size=page_size,
    )


@router.get("/{packet_id}", response_model=PacketDetailResponse)
async def get_packet(
    packet_id: int,
    packet_service: PacketService = Depends(get_packet_service),
) -> PacketDetailResponse:
    return await packet_service.get_packet(packet_id)


@router.post("/{packet_id}/claims", response_model=PacketClaimResponse)
async def claim_packet(
    packet_id: int,
    telegram_user_id: int = Depends(require_telegram_user_id),
    idempotency_key: str = Depends(require_idempotency_key),
    user_service: UserService = Depends(get_user_service),
    claim_service: ClaimService = Depends(get_claim_service),
) -> PacketClaimResponse:
    detail = await user_service.get_user_detail_by_telegram_id(telegram_user_id)
    return await claim_service.claim_packet(
        packet_id=packet_id,
        claimer_user_id=detail.id,
        idempotency_key=idempotency_key,
    )


@router.get("/{packet_id}/claims", response_model=PacketClaimListResponse)
async def list_packet_claims(
    packet_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    claim_service: ClaimService = Depends(get_claim_service),
) -> PacketClaimListResponse:
    return await claim_service.list_packet_claims(
        packet_id, page=page, page_size=page_size
    )


@router.post("/{packet_id}/cancel", response_model=PacketCancelResponse)
async def cancel_scheduled_packet(
    packet_id: int,
    actor_user_id: int = Depends(resolve_actor_user_id),
    packet_service: PacketService = Depends(get_packet_service),
) -> PacketCancelResponse:
    return await packet_service.cancel_scheduled_packet(
        packet_id=packet_id,
        actor_user_id=actor_user_id,
        source_info={"channel": "rest_api"},
    )


@router.post("/{packet_id}/publish", response_model=PacketDetailResponse)
async def publish_packet(
    packet_id: int,
    _operator_id: int = Depends(require_operator_id),
    packet_service: PacketService = Depends(get_packet_service),
) -> PacketDetailResponse:
    return await packet_service.publish_packet(packet_id)


@router.post("/{packet_id}/expire", response_model=PacketExpireResponse)
async def expire_packet(
    packet_id: int,
    _operator_id: int = Depends(require_operator_id),
    packet_service: PacketService = Depends(get_packet_service),
) -> PacketExpireResponse:
    return await packet_service.expire_packet(packet_id)
