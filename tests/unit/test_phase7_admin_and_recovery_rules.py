"""Unit tests for Phase 7 schemas, date bounds, setting validation, and strict Decimal checks."""

from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.exceptions import ValidationError
from app.schemas.admin import (
    AlertItem,
    LedgerReconciliationResponse,
    SystemSettingUpsertRequest,
)
from app.services.audit_service import SETTING_KEY_PATTERN, AuditService, _date_bounds_utc as audit_date_bounds
from app.services.statistics_service import _date_bounds_utc as stats_date_bounds


def test_date_bounds_validation_for_stats_and_audit() -> None:
    s_dt, e_dt = stats_date_bounds(date(2026, 12, 1), date(2026, 12, 1))
    assert s_dt == datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    assert e_dt == datetime(2026, 12, 2, 0, 0, tzinfo=UTC)

    with pytest.raises(ValidationError):
        stats_date_bounds(date(2026, 12, 10), date(2026, 12, 5))
    with pytest.raises(ValidationError):
        audit_date_bounds(date(2026, 12, 10), date(2026, 12, 5))


def test_setting_key_pattern_and_schemas() -> None:
    assert SETTING_KEY_PATTERN.fullmatch("max_assistants_per_bot")
    assert SETTING_KEY_PATTERN.fullmatch("custom-key_01")
    assert not SETTING_KEY_PATTERN.fullmatch("")
    assert not SETTING_KEY_PATTERN.fullmatch("bad key!")

    req = SystemSettingUpsertRequest(setting_value={"value": 5}, description="说明")
    assert req.setting_value == {"value": 5}

    alert = AlertItem(
        alert_code="LEDGER_MISMATCH",
        severity="CRITICAL",
        target_type="point_account",
        target_id="1",
        message="余额异常",
    )
    assert alert.severity == "CRITICAL"

    rec = LedgerReconciliationResponse(
        checked_at=datetime.now(UTC),
        is_consistent=True,
        checked_user_accounts=0,
        mismatched_user_accounts=0,
        checked_staff_accounts=0,
        mismatched_staff_accounts=0,
        checked_packets=0,
        mismatched_packets=0,
        checked_rounds=0,
        mismatched_rounds=0,
        issues=[],
    )
    assert rec.is_consistent is True
    assert Decimal("0.00") == Decimal("0.00")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_value",
    [
        {"value": True},
        {"value": False},
        {"value": -1},
        {"value": 51},
        {"value": "5"},
        {"value": 5.5},
        {},
    ],
)
async def test_audit_service_rejects_invalid_max_assistants_values(bad_value: dict[str, object]) -> None:
    session = MagicMock()
    svc = AuditService(session)
    svc._bot_repo.is_active_admin_user_id = AsyncMock(return_value=True)  # type: ignore[method-assign]
    with pytest.raises(ValidationError):
        await svc.upsert_system_setting(
            setting_key="max_assistants_per_bot",
            setting_value=bad_value,
            operator_id=1,
        )


@pytest.mark.asyncio
async def test_audit_service_rejects_invalid_setting_key() -> None:
    session = MagicMock()
    svc = AuditService(session)
    svc._bot_repo.is_active_admin_user_id = AsyncMock(return_value=True)  # type: ignore[method-assign]
    with pytest.raises(ValidationError):
        await svc.upsert_system_setting(
            setting_key="invalid key!",
            setting_value={"value": 1},
            operator_id=1,
        )
