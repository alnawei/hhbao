"""Historical gift round state-split migration helper (DATABASE.md §14)."""

from app.core.exceptions import ValidationError
from app.models.enums import NextRoundStatus, RoundStatus

_LEGACY_ROUND_STATUS_MAP: dict[str, tuple[RoundStatus, NextRoundStatus]] = {
    "LOCKED": (RoundStatus.BEST_LOCKED, NextRoundStatus.NOT_AVAILABLE),
    "NEXT_ROUND_OPTION": (RoundStatus.SUCCESS, NextRoundStatus.OFFERED),
    "CONFIRMED": (RoundStatus.SUCCESS, NextRoundStatus.CONFIRMED),
    "DECLINED": (RoundStatus.COMPLETED, NextRoundStatus.DECLINED),
    "NEXT_ROUND_CREATED": (RoundStatus.COMPLETED, NextRoundStatus.CREATED),
}

_VALID_MAIN_STATUSES: dict[str, RoundStatus] = {s.value: s for s in RoundStatus}


def migrate_legacy_round_state(
    legacy_status: str,
) -> tuple[RoundStatus, NextRoundStatus]:
    """Map legacy merged round status values into split (round_status, next_round_status)."""
    normalized = legacy_status.strip().upper()
    if normalized in _LEGACY_ROUND_STATUS_MAP:
        return _LEGACY_ROUND_STATUS_MAP[normalized]
    if normalized in _VALID_MAIN_STATUSES:
        return _VALID_MAIN_STATUSES[normalized], NextRoundStatus.NOT_AVAILABLE
    raise ValidationError(f"Unknown legacy round status: {legacy_status}")
