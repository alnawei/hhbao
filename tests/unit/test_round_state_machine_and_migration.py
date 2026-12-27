"""Unit tests for Phase 5 gift round state machine enums, legacy migration, and display formatting."""

from decimal import Decimal

import pytest

from app.core.exceptions import ValidationError
from app.models.enums import NextRoundStatus, RoundEventType, RoundStatus
from app.services.user_display_service import UserDisplayService
from app.utils.round_migration import migrate_legacy_round_state


def test_round_enums_match_frozen_specification() -> None:
    expected_round_statuses = {
        "PENDING",
        "ACTIVE",
        "BEST_LOCKED",
        "SUCCESS",
        "EXPIRED",
        "ROLLBACK",
        "REFUNDED",
        "COMPLETED",
    }
    actual_round_statuses = {s.value for s in RoundStatus}
    assert actual_round_statuses == expected_round_statuses
    assert "LOCKED" not in actual_round_statuses
    assert "NEXT_ROUND_OPTION" not in actual_round_statuses
    assert "CONFIRMED" not in actual_round_statuses
    assert "DECLINED" not in actual_round_statuses
    assert "NEXT_ROUND_CREATED" not in actual_round_statuses

    expected_next_statuses = {
        "NOT_AVAILABLE",
        "OFFERED",
        "CONFIRMED",
        "DECLINED",
        "CREATED",
        "FAILED",
    }
    assert {s.value for s in NextRoundStatus} == expected_next_statuses

    expected_events = {
        "ROUND_CREATED",
        "ROUND_STARTED",
        "CLAIM_CREATED",
        "CLAIM_FROZEN",
        "BEST_CANDIDATE_UPDATED",
        "ROUND_LOCKED",
        "BEST_USER_SELECTED",
        "CLAIM_RELEASED",
        "UNCLAIMED_BALANCE_RETURNED",
        "ROUND_EXPIRED",
        "ROUND_ROLLBACK_STARTED",
        "CLAIM_REFUNDED",
        "NEXT_ROUND_OFFERED",
        "NEXT_ROUND_ACCEPTED",
        "NEXT_ROUND_DECLINED",
        "NEXT_ROUND_CREATED",
        "NEXT_ROUND_FAILED",
        "ROUND_COMPLETED",
    }
    assert len(expected_events) == 18
    assert {e.value for e in RoundEventType} == expected_events


@pytest.mark.parametrize(
    ("legacy", "expected_round", "expected_next"),
    [
        ("LOCKED", RoundStatus.BEST_LOCKED, NextRoundStatus.NOT_AVAILABLE),
        (" locked ", RoundStatus.BEST_LOCKED, NextRoundStatus.NOT_AVAILABLE),
        ("NEXT_ROUND_OPTION", RoundStatus.SUCCESS, NextRoundStatus.OFFERED),
        ("CONFIRMED", RoundStatus.SUCCESS, NextRoundStatus.CONFIRMED),
        ("DECLINED", RoundStatus.COMPLETED, NextRoundStatus.DECLINED),
        ("NEXT_ROUND_CREATED", RoundStatus.COMPLETED, NextRoundStatus.CREATED),
        ("PENDING", RoundStatus.PENDING, NextRoundStatus.NOT_AVAILABLE),
        ("ACTIVE", RoundStatus.ACTIVE, NextRoundStatus.NOT_AVAILABLE),
        ("BEST_LOCKED", RoundStatus.BEST_LOCKED, NextRoundStatus.NOT_AVAILABLE),
        ("SUCCESS", RoundStatus.SUCCESS, NextRoundStatus.NOT_AVAILABLE),
        ("EXPIRED", RoundStatus.EXPIRED, NextRoundStatus.NOT_AVAILABLE),
        ("ROLLBACK", RoundStatus.ROLLBACK, NextRoundStatus.NOT_AVAILABLE),
        ("REFUNDED", RoundStatus.REFUNDED, NextRoundStatus.NOT_AVAILABLE),
        ("COMPLETED", RoundStatus.COMPLETED, NextRoundStatus.NOT_AVAILABLE),
    ],
)
def test_migrate_legacy_round_state_mappings(
    legacy: str,
    expected_round: RoundStatus,
    expected_next: NextRoundStatus,
) -> None:
    round_status, next_status = migrate_legacy_round_state(legacy)
    assert round_status == expected_round
    assert next_status == expected_next


@pytest.mark.parametrize("bad_value", ["", "UNKNOWN", "CANCELLED", "OPEN", "FINISHED"])
def test_migrate_legacy_round_state_rejects_invalid(bad_value: str) -> None:
    with pytest.raises(ValidationError):
        migrate_legacy_round_state(bad_value)


def test_best_user_display_separates_candidate_and_locked_without_raw_id() -> None:
    candidate = UserDisplayService.get_best_user_display(
        123456, "张三", Decimal("8.00"), is_locked=False
    )
    locked = UserDisplayService.get_best_user_display(
        123456, "张三", Decimal("8.00"), is_locked=True
    )
    assert "123456" not in candidate
    assert "123456" not in locked
    assert "*****6 · 张三" in candidate
    assert "*****6 · 张三" in locked
    assert "8.00" in locked
    assert candidate != locked
    assert "已锁定" in locked
    assert "已锁定" not in candidate
