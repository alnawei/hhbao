"""REST API endpoints for Telegram group management, 1:1 Bot binding, and business configs."""

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import (
    get_group_service,
    get_optional_operator_id,
    get_permission_service,
    require_api_key,
    require_operator_id,
)
from app.models.enums import GroupStatus
from app.schemas.group import (
    GroupBindBotRequest,
    GroupConfigResponse,
    GroupConfigUpdateRequest,
    GroupCreateRequest,
    GroupResponse,
)
from app.schemas.point import GroupPermissionResponse, GroupPermissionSetRequest
from app.services.group_service import GroupService
from app.services.permission_service import PermissionService

router = APIRouter(
    prefix="/api/v1/groups",
    tags=["groups"],
    dependencies=[Depends(require_api_key)],
)


@router.get("", response_model=list[GroupResponse])
async def list_groups(
    group_status: GroupStatus | None = Query(default=None, alias="status"),
    group_service: GroupService = Depends(get_group_service),
) -> list[GroupResponse]:
    return await group_service.list_groups(status=group_status)


@router.post("", response_model=GroupResponse, status_code=status.HTTP_201_CREATED)
async def create_group(
    payload: GroupCreateRequest,
    operator_id: int | None = Depends(get_optional_operator_id),
    group_service: GroupService = Depends(get_group_service),
) -> GroupResponse:
    return await group_service.create_group(
        telegram_chat_id=payload.telegram_chat_id,
        group_name=payload.group_name,
        interaction_bot_id=payload.interaction_bot_id,
        operator_id=operator_id,
    )


@router.get("/{group_id}", response_model=GroupResponse)
async def get_group(
    group_id: int,
    group_service: GroupService = Depends(get_group_service),
) -> GroupResponse:
    return await group_service.get_group(group_id)


@router.post("/{group_id}/bind-bot", response_model=GroupResponse)
async def bind_bot(
    group_id: int,
    payload: GroupBindBotRequest,
    operator_id: int | None = Depends(get_optional_operator_id),
    group_service: GroupService = Depends(get_group_service),
) -> GroupResponse:
    return await group_service.bind_interaction_bot(
        group_id=group_id,
        bot_id=payload.interaction_bot_id,
        operator_id=operator_id,
    )


@router.post("/{group_id}/unbind-bot", response_model=GroupResponse)
async def unbind_bot(
    group_id: int,
    operator_id: int | None = Depends(get_optional_operator_id),
    group_service: GroupService = Depends(get_group_service),
) -> GroupResponse:
    return await group_service.unbind_interaction_bot(
        group_id=group_id,
        operator_id=operator_id,
    )


@router.get("/{group_id}/config", response_model=GroupConfigResponse)
async def get_group_config(
    group_id: int,
    group_service: GroupService = Depends(get_group_service),
) -> GroupConfigResponse:
    return await group_service.get_group_config(group_id)


@router.patch("/{group_id}/config", response_model=GroupConfigResponse)
async def update_group_config(
    group_id: int,
    payload: GroupConfigUpdateRequest,
    operator_id: int | None = Depends(get_optional_operator_id),
    group_service: GroupService = Depends(get_group_service),
) -> GroupConfigResponse:
    return await group_service.update_group_config(
        group_id=group_id,
        payload=payload,
        operator_id=operator_id,
    )


@router.get("/{group_id}/permissions", response_model=list[GroupPermissionResponse])
async def list_group_permissions(
    group_id: int,
    _operator_id: int = Depends(require_operator_id),
    permission_service: PermissionService = Depends(get_permission_service),
) -> list[GroupPermissionResponse]:
    rows = await permission_service.list_group_permissions(group_id)
    return [GroupPermissionResponse.model_validate(row) for row in rows]


@router.put("/{group_id}/permissions", response_model=GroupPermissionResponse)
async def set_group_permission(
    group_id: int,
    payload: GroupPermissionSetRequest,
    operator_id: int = Depends(require_operator_id),
    permission_service: PermissionService = Depends(get_permission_service),
) -> GroupPermissionResponse:
    row = await permission_service.set_group_permission(
        group_id=group_id,
        permission_code=payload.permission_code,
        effect=payload.effect,
        operator_id=operator_id,
        role_name=payload.role_name,
        user_id=payload.user_id,
        source_info={"channel": "rest_api"},
    )
    return GroupPermissionResponse.model_validate(row)

