"""REST API endpoints for invitation links, visits, immutable attributions, and separated statistics."""

from datetime import date

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import (
    get_invitation_service,
    require_api_key,
    require_operator_id,
    resolve_actor_user_id,
)
from app.models.enums import InviteLinkStatus
from app.schemas.invitation import (
    InvitationAttributionListResponse,
    InvitationLinkCreateRequest,
    InvitationLinkListResponse,
    InvitationLinkResponse,
    InvitationStatisticsResponse,
    InvitationVisitRequest,
    InvitationVisitResponse,
)
from app.services.invitation_service import InvitationService

router = APIRouter(
    prefix="/api/v1/invitations",
    tags=["invitations"],
    dependencies=[Depends(require_api_key)],
)


# -------------------- Static paths BEFORE /{link_id} -------------------- #
@router.get("/statistics", response_model=InvitationStatisticsResponse)
async def get_invitation_statistics(
    staff_id: int | None = Query(default=None, gt=0),
    bot_id: int | None = Query(default=None, gt=0),
    group_id: int | None = Query(default=None, gt=0),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    actor_user_id: int = Depends(resolve_actor_user_id),
    invitation_service: InvitationService = Depends(get_invitation_service),
) -> InvitationStatisticsResponse:
    return await invitation_service.get_statistics(
        actor_user_id=actor_user_id,
        staff_id=staff_id,
        bot_id=bot_id,
        group_id=group_id,
        start_date=start_date,
        end_date=end_date,
    )


@router.get("/attributions", response_model=InvitationAttributionListResponse)
async def list_invitation_attributions(
    staff_id: int | None = Query(default=None, gt=0),
    bot_id: int | None = Query(default=None, gt=0),
    group_id: int | None = Query(default=None, gt=0),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    actor_user_id: int = Depends(resolve_actor_user_id),
    invitation_service: InvitationService = Depends(get_invitation_service),
) -> InvitationAttributionListResponse:
    return await invitation_service.list_attributions(
        actor_user_id=actor_user_id,
        staff_id=staff_id,
        bot_id=bot_id,
        group_id=group_id,
        page=page,
        page_size=page_size,
    )


@router.post("/visits", response_model=InvitationVisitResponse, status_code=status.HTTP_201_CREATED)
async def record_invitation_visit(
    payload: InvitationVisitRequest,
    invitation_service: InvitationService = Depends(get_invitation_service),
) -> InvitationVisitResponse:
    return await invitation_service.record_visit(
        invite_code=payload.invite_code,
        telegram_user_id=payload.telegram_user_id,
        username=payload.username,
        first_name=payload.first_name,
        last_name=payload.last_name,
        bot_id=payload.bot_id,
    )


@router.get("", response_model=InvitationLinkListResponse)
async def list_invitation_links(
    staff_id: int | None = Query(default=None, gt=0),
    bot_id: int | None = Query(default=None, gt=0),
    group_id: int | None = Query(default=None, gt=0),
    link_status: InviteLinkStatus | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    actor_user_id: int = Depends(resolve_actor_user_id),
    invitation_service: InvitationService = Depends(get_invitation_service),
) -> InvitationLinkListResponse:
    return await invitation_service.list_links(
        actor_user_id=actor_user_id,
        staff_id=staff_id,
        bot_id=bot_id,
        group_id=group_id,
        status=link_status,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=InvitationLinkResponse, status_code=status.HTTP_201_CREATED)
async def get_or_create_invitation_link(
    payload: InvitationLinkCreateRequest,
    actor_user_id: int = Depends(resolve_actor_user_id),
    invitation_service: InvitationService = Depends(get_invitation_service),
) -> InvitationLinkResponse:
    return await invitation_service.get_or_create_primary_link(
        staff_id=payload.staff_id,
        bot_id=payload.bot_id,
        group_id=payload.group_id,
        actor_user_id=actor_user_id,
        source_info={"channel": "rest_api"},
    )


@router.post("/{link_id}/deactivate", response_model=InvitationLinkResponse)
async def deactivate_invitation_link(
    link_id: int,
    operator_id: int = Depends(require_operator_id),
    invitation_service: InvitationService = Depends(get_invitation_service),
) -> InvitationLinkResponse:
    return await invitation_service.deactivate_link(
        link_id=link_id,
        operator_id=operator_id,
        source_info={"channel": "rest_api"},
    )
