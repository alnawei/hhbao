"""Pydantic schemas for point ledger, admin grant/deduct, and RBAC permissions."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StrictStr

from app.models.enums import (
    AdminPermissionCode,
    AdminRole,
    GroupPermissionCode,
    GroupRoleName,
    PermissionEffect,
    PointTransactionType,
    StrEnumBase,
)
from app.schemas.user import PointAccountSummary


class TransactionCategory(StrEnumBase):
    """Filter categories aligned with BOT_FLOW.md §3.3."""

    ALL = "ALL"
    INCOME = "INCOME"
    EXPENSE = "EXPENSE"
    FREEZE = "FREEZE"
    RELEASE = "RELEASE"
    REFUND = "REFUND"


class PointGrantRequest(BaseModel):
    """Admin manual point grant request (requires POINT_GRANT permission)."""

    user_id: int = Field(gt=0)
    amount: StrictInt | StrictFloat | Decimal | StrictStr
    reason: str = Field(default="", max_length=500)
    idempotency_key: str | None = Field(default=None, max_length=100)


class PointDeductRequest(BaseModel):
    """Admin manual point deduction request (requires POINT_DEDUCT permission)."""

    user_id: int = Field(gt=0)
    amount: StrictInt | StrictFloat | Decimal | StrictStr
    reason: str = Field(default="", max_length=500)
    idempotency_key: str | None = Field(default=None, max_length=100)


class PointTransactionResponse(BaseModel):
    """Immutable point ledger entry representation."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    transaction_no: str
    idempotency_key: str
    user_id: int
    operator_id: int | None = None
    transaction_type: PointTransactionType
    amount: Decimal
    available_before: Decimal
    available_after: Decimal
    frozen_before: Decimal
    frozen_after: Decimal
    reason: str | None = None
    reference_type: str | None = None
    reference_id: int | None = None
    created_at: datetime


class PointTransactionListResponse(BaseModel):
    """Paginated point ledger response."""

    items: list[PointTransactionResponse]
    total: int
    page: int
    page_size: int
    category: TransactionCategory


class PointOperationResponse(BaseModel):
    """Response for atomic point grant/deduct and ledger operations."""

    transaction: PointTransactionResponse
    account: PointAccountSummary
    audit_log_id: int | None = None
    is_duplicate: bool = False
    user_notified: bool = False


class AdminPermissionSetRequest(BaseModel):
    """Upsert an independent platform admin permission rule (role XOR user)."""

    role_name: AdminRole | None = None
    user_id: int | None = Field(default=None, gt=0)
    permission_code: AdminPermissionCode
    effect: PermissionEffect


class AdminPermissionResponse(BaseModel):
    """Platform admin permission record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    role_name: str | None = None
    user_id: int | None = None
    permission_code: AdminPermissionCode
    effect: PermissionEffect
    updated_by: int | None = None
    updated_at: datetime


class GroupPermissionSetRequest(BaseModel):
    """Upsert a single-source group permission rule (role XOR user)."""

    role_name: GroupRoleName | None = None
    user_id: int | None = Field(default=None, gt=0)
    permission_code: GroupPermissionCode
    effect: PermissionEffect


class GroupPermissionResponse(BaseModel):
    """Group permission record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    group_id: int
    role_name: str | None = None
    user_id: int | None = None
    permission_code: GroupPermissionCode
    effect: PermissionEffect
    updated_by: int | None = None
    updated_at: datetime
