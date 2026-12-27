"""Unified public user identity masking and display formatter across all Bots."""

from decimal import Decimal

from app.core.exceptions import ValidationError
from app.utils.decimal_utils import format_points


class UserDisplayService:
    """Single source of truth for masked Telegram ID + First Name public displays."""

    @staticmethod
    def mask_telegram_id(telegram_user_id: int | str) -> str:
        """Mask a Telegram ID preserving only the final digit with dynamic leading asterisks."""
        if isinstance(telegram_user_id, bool):
            raise ValidationError("telegram_user_id cannot be a boolean")
        raw = str(telegram_user_id).strip()
        if not raw or not (raw.isascii() and raw.isdigit()):
            raise ValidationError("telegram_user_id must contain only digits")
        stars = "*" * max(len(raw) - 1, 1)
        return f"{stars}{raw[-1]}"

    @staticmethod
    def get_display_name(
        first_name: str | None = None,
        *,
        has_user_profile: bool = True,
    ) -> str:
        """Resolve public display name strictly from First Name without @username dependency."""
        if not has_user_profile:
            return "用户"
        if first_name is None:
            return "Telegram用户"
        cleaned = first_name.strip()
        return cleaned if cleaned else "Telegram用户"

    @staticmethod
    def get_public_user_display(
        telegram_user_id: int | str | None,
        first_name: str | None = None,
        *,
        has_user_profile: bool = True,
    ) -> str:
        """Format masked Telegram ID paired with First Name for public messages."""
        if telegram_user_id is None:
            return "用户"
        masked = UserDisplayService.mask_telegram_id(telegram_user_id)
        name = UserDisplayService.get_display_name(
            first_name,
            has_user_profile=has_user_profile,
        )
        return f"{masked} · {name}"

    @staticmethod
    def get_claim_display(
        telegram_user_id: int | str,
        first_name_snapshot: str | None,
        claim_points: Decimal,
        *,
        has_user_profile: bool = True,
    ) -> str:
        """Format a public claim record line using the captured First Name snapshot."""
        public_user = UserDisplayService.get_public_user_display(
            telegram_user_id,
            first_name_snapshot,
            has_user_profile=has_user_profile,
        )
        return f"{public_user} 获得 {format_points(claim_points)} 积分"

    @staticmethod
    def get_best_user_display(
        telegram_user_id: int | str,
        first_name_snapshot: str | None,
        claim_points: Decimal,
        *,
        is_locked: bool = True,
        has_user_profile: bool = True,
    ) -> str:
        """Format public best claimant status for candidate or locked states."""
        public_user = UserDisplayService.get_public_user_display(
            telegram_user_id,
            first_name_snapshot,
            has_user_profile=has_user_profile,
        )
        formatted_points = format_points(claim_points)
        if is_locked:
            return (
                "🌟 本轮最佳领取者\n\n"
                f"用户：{public_user} 领取积分：{formatted_points} 状态：最佳领取者已锁定"
            )
        return (
            "🌟 当前最佳领取者\n\n"
            f"用户：{public_user} 领取积分：{formatted_points} 状态：候选中"
        )
