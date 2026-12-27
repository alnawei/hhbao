"""Fair integer-cent random red packet splitting (zero float, zero manipulation)."""

from decimal import Decimal
import secrets

from app.core.exceptions import ValidationError
from app.utils.decimal_utils import TWO_PLACES

MIN_SHARE_AMOUNT = Decimal("0.01")


def _to_cents(amount: Decimal) -> int:
    if not amount.is_finite():
        raise ValidationError("amount must be finite")
    exponent = amount.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise ValidationError("amount supports at most 2 decimal places")
    return int((amount.quantize(TWO_PLACES) * 100).to_integral_exact())


def validate_packet_share_bounds(total_points: Decimal, total_count: int) -> None:
    """Enforce minimum 0.01 point per share (total_points >= total_count * 0.01)."""
    if total_count < 1:
        raise ValidationError("红包份数必须大于等于 1")
    min_required = (Decimal(total_count) * MIN_SHARE_AMOUNT).quantize(TWO_PLACES)
    if total_points.quantize(TWO_PLACES) < min_required:
        raise ValidationError(
            "红包总积分不能低于份数 × 0.01",
            details={
                "total_points": f"{total_points.quantize(TWO_PLACES):.2f}",
                "total_count": total_count,
                "min_required": f"{min_required:.2f}",
            },
        )


def compute_next_random_share(remaining_points: Decimal, remaining_count: int) -> Decimal:
    """Compute the next fair random share in integer cents using CSPRNG double-average."""
    if remaining_count < 1:
        raise ValidationError("remaining_count must be >= 1")
    remaining_cents = _to_cents(remaining_points)
    if remaining_cents < remaining_count:
        raise ValidationError("remaining_points is insufficient for remaining_count shares")

    if remaining_count == 1:
        return (Decimal(remaining_cents) / Decimal(100)).quantize(TWO_PLACES)

    max_possible_cents = remaining_cents - (remaining_count - 1)
    double_avg_cents = (2 * remaining_cents) // remaining_count
    upper_cents = min(max_possible_cents, max(1, double_avg_cents))
    share_cents = 1 + secrets.randbelow(upper_cents)
    return (Decimal(share_cents) / Decimal(100)).quantize(TWO_PLACES)
