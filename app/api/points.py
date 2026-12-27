"""REST API endpoints for admin point grant/deduct, ledger queries, and admin_permissions."""

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    get_permission_service,
    get_point_service,
    require_api_key,
    require_idempotency_key,
    require_operator_id,
)
from app.core.exceptions import PermissionDeniedError
from app.schemas.point import (
    AdminPermissionResponse,
    AdminPermissionSetRequest,
    PointDeductRequest,
    PointGrantRequest,
    PointOperationResponse,
    PointTransactionListResponse,
    TransactionCategory,
)
from app.schemas.user import PointAccountSummary
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.utils.decimal_utils import parse_boundary_amount

router = APIRouter(
    prefix="/api/v1/points",
    tags=["points"],
    dependencies=[Depends(require_api_key)],
)


@router.post("/grant", response_model=PointOperationResponse)
async def grant_points(
    payload: PointGrantRequest,
    operator_id: int = Depends(require_operator_id),
    idempotency_key: str = Depends(require_idempotency_key),
    point_service: PointService = Depends(get_point_service),
) -> PointOperationResponse:
    parsed_amount = parse_boundary_amount(payload.amount, field_name="amount")
    return await point_service.admin_grant_points(
        operator_id=operator_id,
        user_id=payload.user_id,
        amount=parsed_amount,
        reason=payload.reason,
        idempotency_key=idempotency_key,
        source_info={"channel": "rest_api"},
    )


@router.post("/deduct", response_model=PointOperationResponse)
async def deduct_points(
    payload: PointDeductRequest,
    operator_id: int = Depends(require_operator_id),
    idempotency_key: str = Depends(require_idempotency_key),
    point_service: PointService = Depends(get_point_service),
) -> PointOperationResponse:
    parsed_amount = parse_boundary_amount(payload.amount, field_name="amount")
    return await point_service.admin_deduct_points(
        operator_id=operator_id,
        user_id=payload.user_id,
        amount=parsed_amount,
        reason=payload.reason,
        idempotency_key=idempotency_key,
        source_info={"channel": "rest_api"},
    )


@router.get("/users/{user_id}", response_model=PointAccountSummary)
async def get_user_points(
    user_id: int,
    _operator_id: int = Depends(require_operator_id),
    point_service: PointService = Depends(get_point_service),
) -> PointAccountSummary:
    return await point_service.get_account_summary(user_id)


@router.get("/users/{user_id}/transactions", response_model=PointTransactionListResponse)
async def get_user_transactions(
    user_id: int,
    category: TransactionCategory = Query(default=TransactionCategory.ALL),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    _operator_id: int = Depends(require_operator_id),
    point_service: PointService = Depends(get_point_service),
) -> PointTransactionListResponse:
    return await point_service.list_transactions(
        user_id,
        category=category,
        page=page,
        page_size=page_size,
    )


@router.get("/admin-permissions", response_model=list[AdminPermissionResponse])
async def list_admin_permissions(
    _operator_id: int = Depends(require_operator_id),
    permission_service: PermissionService = Depends(get_permission_service),
) -> list[AdminPermissionResponse]:
    rows = await permission_service.list_admin_permissions()
    return [AdminPermissionResponse.model_validate(row) for row in rows]


@router.put("/admin-permissions", response_model=AdminPermissionResponse)
async def set_admin_permission(
    payload: AdminPermissionSetRequest,
    operator_id: int = Depends(require_operator_id),
    permission_service: PermissionService = Depends(get_permission_service),
) -> AdminPermissionResponse:
    if not await permission_service.is_super_admin(operator_id):
        raise PermissionDeniedError("Only active SUPER_ADMIN can configure admin_permissions")
    row = await permission_service.set_admin_permission(
        permission_code=payload.permission_code,
        effect=payload.effect,
        operator_id=operator_id,
        role_name=payload.role_name,
        user_id=payload.user_id,
        source_info={"channel": "rest_api"},
    )
    return AdminPermissionResponse.model_validate(row)
