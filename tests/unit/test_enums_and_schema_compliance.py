"""Unit tests verifying frozen enums, DECIMAL precision, single permission source, and excluded features."""

import re

from sqlalchemy import Float, Numeric

from app.models import Base
from app.models.enums import (
    AdminPermissionCode,
    GroupPermissionCode,
    NextRoundStatus,
    PacketStatus,
    PointTransactionType,
    RoundEventType,
    RoundStatus,
    ScheduledTaskType,
    StaffFundRecordType,
    enum_values,
)

EXCLUDED_KEYWORDS = (
    "mine",
    "mines",
    "bomb",
    "jackpot",
    "rake",
    "gamble",
    "gambling",
    "payout",
    "wager",
    "bet",
    "commission",
    "probability",
    "rigged",
    "fake_user",
    "dummy_claim",
    "cash_deposit",
    "cash_withdraw",
)


def _contains_excluded_keyword(identifier: str) -> str | None:
    lowered = identifier.lower()
    for kw in EXCLUDED_KEYWORDS:
        if re.search(rf"(?:^|_){re.escape(kw)}(?:_|$)", lowered):
            return kw
    return None


def test_frozen_enum_counts_and_exact_members() -> None:
    assert len(RoundStatus) == 8
    assert "LOCKED" not in enum_values(RoundStatus)
    assert "BEST_LOCKED" in enum_values(RoundStatus)
    assert "COMPLETED" in enum_values(RoundStatus)
    assert "LOCKED" not in enum_values(PacketStatus)

    assert set(enum_values(NextRoundStatus)) == {
        "NOT_AVAILABLE",
        "OFFERED",
        "CONFIRMED",
        "DECLINED",
        "CREATED",
        "FAILED",
    }

    assert set(enum_values(RoundEventType)) == {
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

    assert len(PointTransactionType) == 13
    assert "ADMIN_DEDUCT" in enum_values(PointTransactionType)
    assert "PACKET_CLAIM_DIRECT" in enum_values(PointTransactionType)
    assert "SCHEDULED_PACKET_FREEZE" in enum_values(PointTransactionType)
    assert "SCHEDULED_PACKET_PUBLISH" in enum_values(PointTransactionType)
    assert "SCHEDULED_PACKET_CANCEL_REFUND" in enum_values(PointTransactionType)

    assert len(StaffFundRecordType) == 8
    assert "ROUND_UNCLAIMED_RETURN" in enum_values(StaffFundRecordType)

    assert len(ScheduledTaskType) == 6
    assert "ROUND_RECOVERY" in enum_values(ScheduledTaskType)
    assert "NEXT_ROUND_OFFER_EXPIRE" in enum_values(ScheduledTaskType)

    assert len(GroupPermissionCode) == 8
    assert "ROUND_MANAGE" in enum_values(GroupPermissionCode)
    assert set(enum_values(AdminPermissionCode)) == {"POINT_GRANT", "POINT_DEDUCT"}


def test_group_bot_configs_has_no_legacy_permission_columns() -> None:
    cols = set(Base.metadata.tables["group_bot_configs"].columns.keys())
    for forbidden in ("allow_user_create", "allow_staff_create", "allow_admin_create"):
        assert forbidden not in cols
    for required in (
        "min_packet_amount",
        "max_packet_amount",
        "default_packet_count",
        "min_packet_count",
        "max_packet_count",
        "default_expire_minutes",
        "min_expire_minutes",
        "max_expire_minutes",
        "participation_balance_threshold",
        "enable_normal_packet",
        "enable_welfare_packet",
        "enable_scheduled",
        "enable_best_claimant",
        "enable_gift_round",
    ):
        assert required in cols


def test_all_tables_use_numeric_18_2_and_zero_float_columns() -> None:
    assert len(Base.metadata.tables) == 27
    for table_name, table in Base.metadata.tables.items():
        for col in table.columns:
            assert not isinstance(col.type, Float), (
                f"Forbidden Float column {table_name}.{col.name}"
            )
            if isinstance(col.type, Numeric):
                assert col.type.precision == 18 and col.type.scale == 2, (
                    f"Expected DECIMAL(18,2) for {table_name}.{col.name}"
                )


def test_zero_excluded_features_in_schema() -> None:
    assert _contains_excluded_keyword("mine_packet") == "mine"
    assert _contains_excluded_keyword("determined_at") is None

    for table_name, table in Base.metadata.tables.items():
        bad = _contains_excluded_keyword(table_name)
        assert bad is None, f"Excluded keyword {bad} in table {table_name}"
        for col in table.columns:
            bad = _contains_excluded_keyword(col.name)
            assert bad is None, f"Excluded keyword {bad} in column {table_name}.{col.name}"
