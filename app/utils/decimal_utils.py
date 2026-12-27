"""Strict Decimal helpers for entertainment point validation and formatting."""

from decimal import Decimal, InvalidOperation

from app.core.exceptions import ValidationError

ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")


def parse_decimal_amount(
    value: Decimal | str | int,
    *,
    allow_zero: bool = False,
    max_scale: int = 2,
    field_name: str = "amount",
) -> Decimal:
    """Parse and validate a point amount strictly without float arithmetic."""
    if isinstance(value, bool):
        raise ValidationError(f"{field_name} cannot be a boolean")
    if isinstance(value, float):
        raise ValidationError(f"{field_name} must not use float; pass Decimal or string")

    if isinstance(value, Decimal):
        raw = value
    elif isinstance(value, int):
        raw = Decimal(value)
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValidationError(f"{field_name} must not be empty")
        try:
            raw = Decimal(stripped)
        except InvalidOperation as exc:
            raise ValidationError(f"{field_name} is not a valid decimal number") from exc
    else:
        raise ValidationError(f"{field_name} has unsupported type")

    if not raw.is_finite():
        raise ValidationError(f"{field_name} must be a finite decimal number")

    exponent = raw.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -max_scale:
        raise ValidationError(f"{field_name} supports at most {max_scale} decimal places")

    if allow_zero:
        if raw < ZERO:
            raise ValidationError(f"{field_name} must be greater than or equal to 0")
    else:
        if raw <= ZERO:
            raise ValidationError(f"{field_name} must be greater than 0")

    return raw.quantize(TWO_PLACES)


def parse_boundary_amount(
    value: Decimal | str | int | float,
    *,
    allow_zero: bool = False,
    max_scale: int = 2,
    field_name: str = "amount",
) -> Decimal:
    """Convert external JSON numeric boundary safely via str before strict Decimal validation."""
    if isinstance(value, bool):
        raise ValidationError(f"{field_name} cannot be a boolean")
    if isinstance(value, float):
        return parse_decimal_amount(
            str(value),
            allow_zero=allow_zero,
            max_scale=max_scale,
            field_name=field_name,
        )
    return parse_decimal_amount(
        value,
        allow_zero=allow_zero,
        max_scale=max_scale,
        field_name=field_name,
    )


def format_points(value: Decimal) -> str:
    """Format a Decimal point value with exactly two fractional digits."""
    return f"{value.quantize(TWO_PLACES):.2f}"
