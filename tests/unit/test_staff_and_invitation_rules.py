"""Unit tests for Phase 6 staff and invitation domain validation rules."""

from datetime import date
from decimal import Decimal

from pydantic import ValidationError as PydanticValidationError
import pytest

from app.core.exceptions import ValidationError
from app.models.enums import RewardReviewStatus
from app.schemas.staff import (
    MaxAssistantsSettingRequest,
    StaffCreateRequest,
    StaffFundMutationRequest,
    StaffRewardReviewCreateRequest,
    StaffRewardReviewDecisionRequest,
)
from app.services.invitation_service import (
    _date_bounds_utc as inv_date_bounds_utc,
    build_deep_link_url,
    generate_invite_code,
)
from app.services.staff_service import _date_bounds_utc as staff_date_bounds_utc
from app.utils.decimal_utils import parse_boundary_amount


def test_generate_invite_code_and_deep_link() -> None:
    codes = {generate_invite_code() for _ in range(50)}
    assert len(codes) == 50
    for code in codes:
        assert code.startswith("inv_")
        assert len(code) == 16
        assert code.replace("_", "").isalnum()

    assert (
        build_deep_link_url("@group_helper_bot", "inv_abcdef123456")
        == "https://t.me/group_helper_bot?start=inv_abcdef123456"
    )
    assert (
        build_deep_link_url("  group_helper_bot  ", "inv_001122334455")
        == "https://t.me/group_helper_bot?start=inv_001122334455"
    )


def test_staff_create_request_xor_validation() -> None:
    assert StaffCreateRequest(user_id=1).user_id == 1
    assert StaffCreateRequest(telegram_user_id=123456).telegram_user_id == 123456

    with pytest.raises(PydanticValidationError):
        StaffCreateRequest()
    with pytest.raises(PydanticValidationError):
        StaffCreateRequest(user_id=1, telegram_user_id=123456)
    with pytest.raises(PydanticValidationError):
        StaffCreateRequest(user_id=0)


@pytest.mark.parametrize("bad_amount", [0, "0.00", -10, "-0.01", "1.234", "abc", ""])
def test_staff_fund_mutation_rejects_invalid_amounts(bad_amount: object) -> None:
    req = StaffFundMutationRequest(amount=bad_amount, reason="测试划拨")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        parse_boundary_amount(req.amount, field_name="amount")


def test_staff_fund_mutation_accepts_valid_decimal_amounts() -> None:
    assert parse_boundary_amount("0.01", field_name="amount") == Decimal("0.01")
    assert parse_boundary_amount("150.5", field_name="amount") == Decimal("150.50")
    assert parse_boundary_amount(200, field_name="amount") == Decimal("200.00")


def test_reward_review_schemas_and_decimal_boundaries() -> None:
    ok = StaffRewardReviewCreateRequest(
        staff_id=1,
        period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 1),
        reward_points="0.00",
    )
    assert parse_boundary_amount(ok.reward_points, field_name="reward_points", allow_zero=True) == Decimal(
        "0.00"
    )
    assert parse_boundary_amount("12.34", field_name="reward_points", allow_zero=True) == Decimal("12.34")

    with pytest.raises(PydanticValidationError):
        StaffRewardReviewCreateRequest(
            staff_id=1,
            period_start=date(2026, 12, 10),
            period_end=date(2026, 12, 1),
            reward_points="10.00",
        )
    with pytest.raises(ValidationError):
        parse_boundary_amount("-1.00", field_name="reward_points", allow_zero=True)
    with pytest.raises(ValidationError):
        parse_boundary_amount("1.999", field_name="reward_points", allow_zero=True)

    assert (
        StaffRewardReviewDecisionRequest(review_status=RewardReviewStatus.APPROVED).review_status
        == RewardReviewStatus.APPROVED
    )
    assert (
        StaffRewardReviewDecisionRequest(review_status=RewardReviewStatus.REJECTED).review_status
        == RewardReviewStatus.REJECTED
    )
    with pytest.raises(PydanticValidationError):
        StaffRewardReviewDecisionRequest(review_status=RewardReviewStatus.PENDING)


def test_max_assistants_setting_bounds() -> None:
    assert MaxAssistantsSettingRequest(max_assistants_per_bot=0).max_assistants_per_bot == 0
    assert MaxAssistantsSettingRequest(max_assistants_per_bot=5).max_assistants_per_bot == 5
    assert MaxAssistantsSettingRequest(max_assistants_per_bot=50).max_assistants_per_bot == 50

    with pytest.raises(PydanticValidationError):
        MaxAssistantsSettingRequest(max_assistants_per_bot=-1)
    with pytest.raises(PydanticValidationError):
        MaxAssistantsSettingRequest(max_assistants_per_bot=51)


def test_date_bounds_reject_reversed_range() -> None:
    with pytest.raises(ValidationError):
        staff_date_bounds_utc(date(2026, 12, 20), date(2026, 12, 1))
    with pytest.raises(ValidationError):
        inv_date_bounds_utc(date(2026, 12, 20), date(2026, 12, 1))
