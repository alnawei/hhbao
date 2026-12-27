"""REST API endpoints for staff directory, 1-primary/N-assistant assignments, gift funds, stats, and reward reviews."""

from datetime import date

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import (
    get_staff_fund_service,
    get_staff_service,
    require_api_key,
    require_idempotency_key,
    require_operator_id,
    resolve_actor_user_id,
)
from app.models.enums import RewardReviewStatus, StaffFundRecordType, StaffStatus
from app.schemas.staff import (
    BotAssignmentCreateRequest,
    BotAssignmentItem,
    BotStaffOverviewResponse,
    MaxAssistantsSettingRequest,
    MaxAssistantsSettingResponse,
    StaffCreateRequest,
    StaffDetailResponse,
    StaffFundAccountSummary,
    StaffFundMutationRequest,
    StaffFundMutationResponse,
    StaffFundRecordItem,
    StaffFundRecordListResponse,
    StaffListResponse,
    StaffRewardReviewCreateRequest,
    StaffRewardReviewDecisionRequest,
    StaffRewardReviewListResponse,
    StaffRewardReviewResponse,
    StaffStatisticsResponse,
    StaffStatusUpdateRequest,
)
from app.services.staff_fund_service import StaffFundService
from app.services.staff_service import StaffService, _to_fund_summary
from app.utils.decimal_utils import parse_boundary_amount

router = APIRouter(
    prefix="/api/v1/staff",
    tags=["staff"],
    dependencies=[Depends(require_api_key)],
)


# -------------------- Static paths BEFORE /{staff_id} -------------------- #
@router.get("/settings/max-assistants", response_model=MaxAssistantsSettingResponse)
async def get_max_assistants_setting(
    operator_id: int = Depends(require_operator_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> MaxAssistantsSettingResponse:
    return await staff_service.get_max_assistants_setting(operator_id=operator_id)


@router.put("/settings/max-assistants", response_model=MaxAssistantsSettingResponse)
async def update_max_assistants_setting(
    payload: MaxAssistantsSettingRequest,
    operator_id: int = Depends(require_operator_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> MaxAssistantsSettingResponse:
    return await staff_service.update_max_assistants_setting(
        max_assistants_per_bot=payload.max_assistants_per_bot,
        operator_id=operator_id,
        source_info={"channel": "rest_api"},
    )


@router.post(
    "/assignments",
    response_model=BotAssignmentItem,
    status_code=status.HTTP_201_CREATED,
)
async def assign_bot_staff(
    payload: BotAssignmentCreateRequest,
    operator_id: int = Depends(require_operator_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> BotAssignmentItem:
    return await staff_service.assign_bot_staff(
        bot_id=payload.bot_id,
        staff_id=payload.staff_id,
        assignment_role=payload.assignment_role,
        operator_id=operator_id,
        source_info={"channel": "rest_api"},
    )


@router.delete("/assignments/{assignment_id}", response_model=BotAssignmentItem)
async def remove_bot_staff(
    assignment_id: int,
    operator_id: int = Depends(require_operator_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> BotAssignmentItem:
    return await staff_service.remove_bot_staff(
        assignment_id=assignment_id,
        operator_id=operator_id,
        source_info={"channel": "rest_api"},
    )


@router.get("/bots/{bot_id}/overview", response_model=BotStaffOverviewResponse)
async def get_bot_staff_overview(
    bot_id: int,
    staff_service: StaffService = Depends(get_staff_service),
) -> BotStaffOverviewResponse:
    return await staff_service.get_bot_staff_overview(bot_id)


@router.get("/reward-reviews", response_model=StaffRewardReviewListResponse)
async def list_reward_reviews(
    staff_id: int | None = Query(default=None, gt=0),
    review_status: RewardReviewStatus | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    actor_user_id: int = Depends(resolve_actor_user_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> StaffRewardReviewListResponse:
    return await staff_service.list_reward_reviews(
        actor_user_id=actor_user_id,
        staff_id=staff_id,
        review_status=review_status,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/reward-reviews",
    response_model=StaffRewardReviewResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_reward_review(
    payload: StaffRewardReviewCreateRequest,
    operator_id: int = Depends(require_operator_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> StaffRewardReviewResponse:
    parsed_pts = parse_boundary_amount(
        payload.reward_points, field_name="reward_points", allow_zero=True
    )
    return await staff_service.create_reward_review(
        staff_id=payload.staff_id,
        period_start=payload.period_start,
        period_end=payload.period_end,
        reward_points=parsed_pts,
        review_note=payload.review_note,
        operator_id=operator_id,
        source_info={"channel": "rest_api"},
    )


@router.post("/reward-reviews/{review_id}/decide", response_model=StaffRewardReviewResponse)
async def decide_reward_review(
    review_id: int,
    payload: StaffRewardReviewDecisionRequest,
    operator_id: int = Depends(require_operator_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> StaffRewardReviewResponse:
    return await staff_service.decide_reward_review(
        review_id=review_id,
        review_status=payload.review_status,
        review_note=payload.review_note,
        operator_id=operator_id,
        source_info={"channel": "rest_api"},
    )


# -------------------- Staff Collection & Detail -------------------- #
@router.get("", response_model=StaffListResponse)
async def list_staff(
    staff_status: StaffStatus | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    operator_id: int = Depends(require_operator_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> StaffListResponse:
    return await staff_service.list_staff(
        operator_id=operator_id,
        status=staff_status,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=StaffDetailResponse, status_code=status.HTTP_201_CREATED)
async def add_staff(
    payload: StaffCreateRequest,
    operator_id: int = Depends(require_operator_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> StaffDetailResponse:
    return await staff_service.add_staff(
        operator_id=operator_id,
        user_id=payload.user_id,
        telegram_user_id=payload.telegram_user_id,
        source_info={"channel": "rest_api"},
    )


@router.get("/{staff_id}", response_model=StaffDetailResponse)
async def get_staff_detail(
    staff_id: int,
    actor_user_id: int = Depends(resolve_actor_user_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> StaffDetailResponse:
    return await staff_service.get_staff_detail(staff_id, actor_user_id=actor_user_id)


@router.patch("/{staff_id}/status", response_model=StaffDetailResponse)
async def update_staff_status(
    staff_id: int,
    payload: StaffStatusUpdateRequest,
    operator_id: int = Depends(require_operator_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> StaffDetailResponse:
    return await staff_service.update_staff_status(
        staff_id=staff_id,
        staff_status=payload.staff_status,
        operator_id=operator_id,
        source_info={"channel": "rest_api"},
    )


@router.get("/{staff_id}/fund-account", response_model=StaffFundAccountSummary)
async def get_staff_fund_account(
    staff_id: int,
    actor_user_id: int = Depends(resolve_actor_user_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> StaffFundAccountSummary:
    return await staff_service.get_staff_fund_summary(staff_id, actor_user_id=actor_user_id)


@router.post("/{staff_id}/fund-account/allocate", response_model=StaffFundMutationResponse)
async def allocate_staff_funds(
    staff_id: int,
    payload: StaffFundMutationRequest,
    operator_id: int = Depends(require_operator_id),
    idempotency_key: str = Depends(require_idempotency_key),
    fund_service: StaffFundService = Depends(get_staff_fund_service),
) -> StaffFundMutationResponse:
    parsed_amt = parse_boundary_amount(payload.amount, field_name="amount")
    res = await fund_service.allocate_funds(
        staff_id=staff_id,
        amount=parsed_amt,
        operator_id=operator_id,
        reason=payload.reason,
        idempotency_key=idempotency_key,
        source_info={"channel": "rest_api"},
    )
    return StaffFundMutationResponse(
        record=StaffFundRecordItem.model_validate(res.record),
        account=_to_fund_summary(res.account),
        is_duplicate=res.is_duplicate,
    )


@router.post("/{staff_id}/fund-account/reclaim", response_model=StaffFundMutationResponse)
async def reclaim_staff_funds(
    staff_id: int,
    payload: StaffFundMutationRequest,
    operator_id: int = Depends(require_operator_id),
    idempotency_key: str = Depends(require_idempotency_key),
    fund_service: StaffFundService = Depends(get_staff_fund_service),
) -> StaffFundMutationResponse:
    parsed_amt = parse_boundary_amount(payload.amount, field_name="amount")
    res = await fund_service.reclaim_funds(
        staff_id=staff_id,
        amount=parsed_amt,
        operator_id=operator_id,
        reason=payload.reason,
        idempotency_key=idempotency_key,
        source_info={"channel": "rest_api"},
    )
    return StaffFundMutationResponse(
        record=StaffFundRecordItem.model_validate(res.record),
        account=_to_fund_summary(res.account),
        is_duplicate=res.is_duplicate,
    )


@router.get("/{staff_id}/fund-account/records", response_model=StaffFundRecordListResponse)
async def list_staff_fund_records(
    staff_id: int,
    record_type: StaffFundRecordType | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    actor_user_id: int = Depends(resolve_actor_user_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> StaffFundRecordListResponse:
    return await staff_service.list_staff_fund_records(
        staff_id,
        actor_user_id=actor_user_id,
        record_type=record_type,
        page=page,
        page_size=page_size,
    )


@router.get("/{staff_id}/statistics", response_model=StaffStatisticsResponse)
async def get_staff_statistics(
    staff_id: int,
    group_id: int | None = Query(default=None, gt=0),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    actor_user_id: int = Depends(resolve_actor_user_id),
    staff_service: StaffService = Depends(get_staff_service),
) -> StaffStatisticsResponse:
    return await staff_service.get_staff_statistics(
        staff_id=staff_id,
        actor_user_id=actor_user_id,
        group_id=group_id,
        start_date=start_date,
        end_date=end_date,
    )
