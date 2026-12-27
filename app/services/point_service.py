"""Single-source PointService enforcing DECIMAL(18,2), FOR UPDATE locks, idempotency, and audit logs."""

import secrets
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AccountFrozenError,
    IdempotencyConflictError,
    InsufficientBalanceError,
    NotFoundError,
    ValidationError,
)
from app.core.logging import get_logger
from app.models.enums import AdminPermissionCode, PointTransactionType, UserStatus
from app.models.point import PointAccount, PointTransaction
from app.repositories.audit_repository import AuditRepository
from app.repositories.point_repository import PointRepository
from app.repositories.user_repository import UserRepository
from app.schemas.point import (
    PointOperationResponse,
    PointTransactionListResponse,
    PointTransactionResponse,
    TransactionCategory,
)
from app.schemas.user import PointAccountSummary
from app.services.permission_service import PermissionService
from app.services.user_service import build_point_account_summary
from app.utils.decimal_utils import TWO_PLACES, format_points, parse_decimal_amount

logger = get_logger(__name__)

CATEGORY_TYPES: dict[TransactionCategory, tuple[str, ...]] = {
    TransactionCategory.INCOME: (
        PointTransactionType.ADMIN_GRANT.value,
        PointTransactionType.WELFARE_GRANT.value,
        PointTransactionType.PACKET_CLAIM_DIRECT.value,
    ),
    TransactionCategory.EXPENSE: (
        PointTransactionType.ADMIN_DEDUCT.value,
        PointTransactionType.PACKET_CREATE.value,
        PointTransactionType.SCHEDULED_PACKET_PUBLISH.value,
        PointTransactionType.NEXT_ROUND_CREATE.value,
    ),
    TransactionCategory.FREEZE: (
        PointTransactionType.SCHEDULED_PACKET_FREEZE.value,
        PointTransactionType.PACKET_CLAIM_FREEZE.value,
    ),
    TransactionCategory.RELEASE: (PointTransactionType.CLAIM_RELEASE.value,),
    TransactionCategory.REFUND: (
        PointTransactionType.CLAIM_REFUND.value,
        PointTransactionType.PACKET_REFUND.value,
        PointTransactionType.SCHEDULED_PACKET_CANCEL_REFUND.value,
    ),
}


class UserNotifier(Protocol):
    """Best-effort post-commit user notification interface."""

    async def notify_user(self, telegram_user_id: int, text: str) -> bool: ...


def _generate_transaction_no() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return f"TX{stamp}{secrets.token_hex(6).upper()}"


def _validate_idempotency_key(idempotency_key: str) -> str:
    clean_key = idempotency_key.strip()
    if not clean_key:
        raise ValidationError("idempotency_key is required")
    if len(clean_key) > 100:
        raise ValidationError("idempotency_key must be at most 100 characters")
    return clean_key


def _to_tx_response(tx: PointTransaction) -> PointTransactionResponse:
    return PointTransactionResponse.model_validate(tx)


class PointService:
    """Atomic, idempotent entertainment point ledger service (single write path)."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        notifier: UserNotifier | None = None,
    ) -> None:
        self._session = session
        self._point_repo = PointRepository(session)
        self._user_repo = UserRepository(session)
        self._audit_repo = AuditRepository(session)
        self._permission_service = PermissionService(session)
        self._notifier = notifier

    async def _require_user(self, user_id: int, *, require_active: bool = False) -> Any:
        user = await self._user_repo.get_by_id(user_id)
        if user is None:
            raise NotFoundError(f"User {user_id} not found")
        if require_active and user.status != UserStatus.ACTIVE.value:
            raise AccountFrozenError(
                "账户当前处于冻结或禁用状态，无法使用积分。",
                details={"user_id": user_id, "status": user.status},
            )
        return user

    async def _check_existing_idempotent(
        self,
        *,
        idempotency_key: str,
        user_id: int,
        transaction_type: PointTransactionType,
        expected_amount: Decimal,
        account: PointAccount,
    ) -> PointOperationResponse | None:
        existing = await self._point_repo.get_transaction_by_idempotency_key(idempotency_key)
        if existing is None:
            return None
        if (
            existing.user_id != user_id
            or existing.transaction_type != transaction_type.value
            or Decimal(existing.amount).quantize(TWO_PLACES) != expected_amount
        ):
            raise IdempotencyConflictError(
                "idempotency_key already used for a different point operation",
                details={"idempotency_key": idempotency_key},
            )
        return PointOperationResponse(
            transaction=_to_tx_response(existing),
            account=build_point_account_summary(account),
            audit_log_id=None,
            is_duplicate=True,
            user_notified=False,
        )

    async def _notify_safely(self, telegram_user_id: int, text: str) -> bool:
        if self._notifier is None:
            return False
        try:
            return bool(await self._notifier.notify_user(telegram_user_id, text))
        except Exception as exc:
            logger.warning(
                "point_user_notification_failed",
                telegram_user_id=telegram_user_id,
                error_type=type(exc).__name__,
            )
            return False

    async def _refresh_account_summary(self, account: PointAccount) -> PointAccountSummary:
        """Load server-side onupdate updated_at without overwriting this tx's snapshot."""
        await self._session.refresh(account, attribute_names=["updated_at"])
        return build_point_account_summary(account)

    async def get_account_summary(self, user_id: int) -> PointAccountSummary:
        await self._require_user(user_id)
        account = await self._point_repo.get_account_by_user_id(user_id)
        if account is None:
            await self._point_repo.ensure_account(user_id)
            account = await self._point_repo.get_account_by_user_id(user_id)
            assert account is not None
        return build_point_account_summary(account)

    async def list_transactions(
        self,
        user_id: int,
        *,
        category: TransactionCategory = TransactionCategory.ALL,
        page: int = 1,
        page_size: int = 10,
    ) -> PointTransactionListResponse:
        await self._require_user(user_id)
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        tx_types = CATEGORY_TYPES.get(category)
        items, total = await self._point_repo.list_transactions(
            user_id,
            transaction_types=tx_types,
            page=page,
            page_size=page_size,
        )
        return PointTransactionListResponse(
            items=[_to_tx_response(tx) for tx in items],
            total=total,
            page=page,
            page_size=page_size,
            category=category,
        )

    async def admin_grant_points(
        self,
        *,
        operator_id: int,
        user_id: int,
        amount: Decimal | str | int,
        reason: str,
        idempotency_key: str,
        source_info: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> PointOperationResponse:
        """Grant available points after verifying independent POINT_GRANT permission."""
        await self._permission_service.require_admin_permission(
            operator_id,
            AdminPermissionCode.POINT_GRANT,
        )
        clean_key = _validate_idempotency_key(idempotency_key)
        parsed_amount = parse_decimal_amount(amount, field_name="amount")
        clean_reason = reason.strip() or "管理员发放积分"
        target_user = await self._require_user(user_id, require_active=False)

        account = await self._point_repo.get_account_for_update(user_id)
        dup = await self._check_existing_idempotent(
            idempotency_key=clean_key,
            user_id=user_id,
            transaction_type=PointTransactionType.ADMIN_GRANT,
            expected_amount=parsed_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        avail_after = (avail_before + parsed_amount).quantize(TWO_PLACES)
        frozen_after = frozen_before

        try:
            account.available_balance = avail_after
            account.total_earned = (Decimal(account.total_earned) + parsed_amount).quantize(
                TWO_PLACES
            )
            tx = await self._point_repo.create_transaction(
                transaction_no=_generate_transaction_no(),
                idempotency_key=clean_key,
                user_id=user_id,
                operator_id=operator_id,
                transaction_type=PointTransactionType.ADMIN_GRANT.value,
                amount=parsed_amount,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_after,
                reason=clean_reason,
                reference_type="ADMIN_GRANT",
                reference_id=user_id,
            )
            audit = await self._audit_repo.record(
                action_type="ADMIN_GRANT",
                target_type="user",
                target_id=user_id,
                operator_id=operator_id,
                transaction_id=tx.id,
                before_data={
                    "available_balance": format_points(avail_before),
                    "frozen_balance": format_points(frozen_before),
                },
                after_data={
                    "available_balance": format_points(avail_after),
                    "frozen_balance": format_points(frozen_after),
                    "amount": format_points(parsed_amount),
                    "reason": clean_reason,
                },
                source_info=source_info,
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate idempotency_key detected") from exc
        except Exception:
            await self._session.rollback()
            raise

        notified = False
        if commit:
            notified = await self._notify_safely(
                target_user.telegram_user_id,
                (
                    f"💰 管理员已为您发放 {format_points(parsed_amount)} 积分\n"
                    f"原因：{clean_reason}\n"
                    f"当前可用积分：{format_points(avail_after)}"
                ),
            )
        return PointOperationResponse(
            transaction=_to_tx_response(tx),
            account=await self._refresh_account_summary(account),
            audit_log_id=audit.id,
            is_duplicate=False,
            user_notified=notified,
        )

    async def admin_deduct_points(
        self,
        *,
        operator_id: int,
        user_id: int,
        amount: Decimal | str | int,
        reason: str,
        idempotency_key: str,
        source_info: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> PointOperationResponse:
        """Deduct available points only (never frozen) with negative ADMIN_DEDUCT ledger & audit."""
        await self._permission_service.require_admin_permission(
            operator_id,
            AdminPermissionCode.POINT_DEDUCT,
        )
        clean_key = _validate_idempotency_key(idempotency_key)
        parsed_amount = parse_decimal_amount(amount, field_name="amount")
        clean_reason = reason.strip()
        if not clean_reason:
            raise ValidationError("扣除原因不能为空")
        target_user = await self._require_user(user_id, require_active=False)

        account = await self._point_repo.get_account_for_update(user_id)
        negative_amount = (-parsed_amount).quantize(TWO_PLACES)
        dup = await self._check_existing_idempotent(
            idempotency_key=clean_key,
            user_id=user_id,
            transaction_type=PointTransactionType.ADMIN_DEDUCT,
            expected_amount=negative_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        if avail_before < parsed_amount:
            if avail_before + frozen_before >= parsed_amount:
                msg = "可用积分不足（冻结积分不可扣除）"
            else:
                msg = "可用积分不足，无法扣除"
            raise InsufficientBalanceError(
                msg,
                details={
                    "available_balance": format_points(avail_before),
                    "frozen_balance": format_points(frozen_before),
                    "requested_amount": format_points(parsed_amount),
                },
            )

        avail_after = (avail_before - parsed_amount).quantize(TWO_PLACES)
        frozen_after = frozen_before

        try:
            account.available_balance = avail_after
            account.total_spent = (Decimal(account.total_spent) + parsed_amount).quantize(
                TWO_PLACES
            )
            tx = await self._point_repo.create_transaction(
                transaction_no=_generate_transaction_no(),
                idempotency_key=clean_key,
                user_id=user_id,
                operator_id=operator_id,
                transaction_type=PointTransactionType.ADMIN_DEDUCT.value,
                amount=negative_amount,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_after,
                reason=clean_reason,
                reference_type="ADMIN_DEDUCT",
                reference_id=user_id,
            )
            audit = await self._audit_repo.record(
                action_type="ADMIN_DEDUCT",
                target_type="user",
                target_id=user_id,
                operator_id=operator_id,
                transaction_id=tx.id,
                before_data={
                    "available_balance": format_points(avail_before),
                    "frozen_balance": format_points(frozen_before),
                },
                after_data={
                    "available_balance": format_points(avail_after),
                    "frozen_balance": format_points(frozen_after),
                    "amount": format_points(negative_amount),
                    "reason": clean_reason,
                },
                source_info=source_info,
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate idempotency_key detected") from exc
        except Exception:
            await self._session.rollback()
            raise

        notified = False
        if commit:
            notified = await self._notify_safely(
                target_user.telegram_user_id,
                (
                    f"📤 管理员已扣除您 {format_points(parsed_amount)} 可用积分\n"
                    f"原因：{clean_reason}\n"
                    f"当前可用积分：{format_points(avail_after)}\n"
                    f"冻结积分：{format_points(frozen_after)}（未受影响）"
                ),
            )
        return PointOperationResponse(
            transaction=_to_tx_response(tx),
            account=await self._refresh_account_summary(account),
            audit_log_id=audit.id,
            is_duplicate=False,
            user_notified=notified,
        )

    async def freeze_available_points(
        self,
        *,
        user_id: int,
        amount: Decimal | str | int,
        transaction_type: PointTransactionType,
        idempotency_key: str,
        operator_id: int | None = None,
        reason: str | None = None,
        reference_type: str | None = None,
        reference_id: int | None = None,
        commit: bool = True,
    ) -> PointOperationResponse:
        """Move points from available_balance into frozen_balance (e.g. scheduled packet pre-freeze)."""
        clean_key = _validate_idempotency_key(idempotency_key)
        parsed_amount = parse_decimal_amount(amount, field_name="amount")
        await self._require_user(user_id, require_active=True)

        account = await self._point_repo.get_account_for_update(user_id)
        ledger_amount = (-parsed_amount).quantize(TWO_PLACES)
        dup = await self._check_existing_idempotent(
            idempotency_key=clean_key,
            user_id=user_id,
            transaction_type=transaction_type,
            expected_amount=ledger_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        if avail_before < parsed_amount:
            raise InsufficientBalanceError(
                "可用积分不足，无法冻结。",
                details={
                    "available_balance": format_points(avail_before),
                    "requested_amount": format_points(parsed_amount),
                },
            )

        avail_after = (avail_before - parsed_amount).quantize(TWO_PLACES)
        frozen_after = (frozen_before + parsed_amount).quantize(TWO_PLACES)
        try:
            account.available_balance = avail_after
            account.frozen_balance = frozen_after
            tx = await self._point_repo.create_transaction(
                transaction_no=_generate_transaction_no(),
                idempotency_key=clean_key,
                user_id=user_id,
                operator_id=operator_id,
                transaction_type=transaction_type.value,
                amount=ledger_amount,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_after,
                reason=reason,
                reference_type=reference_type,
                reference_id=reference_id,
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate idempotency_key detected") from exc
        except Exception:
            await self._session.rollback()
            raise

        return PointOperationResponse(
            transaction=_to_tx_response(tx),
            account=await self._refresh_account_summary(account),
            is_duplicate=False,
        )

    async def credit_frozen_points(
        self,
        *,
        user_id: int,
        amount: Decimal | str | int,
        transaction_type: PointTransactionType,
        idempotency_key: str,
        operator_id: int | None = None,
        reason: str | None = None,
        reference_type: str | None = None,
        reference_id: int | None = None,
        commit: bool = True,
    ) -> PointOperationResponse:
        """Credit claimed gift-round points directly into frozen_balance."""
        clean_key = _validate_idempotency_key(idempotency_key)
        parsed_amount = parse_decimal_amount(amount, field_name="amount")
        await self._require_user(user_id, require_active=True)

        account = await self._point_repo.get_account_for_update(user_id)
        dup = await self._check_existing_idempotent(
            idempotency_key=clean_key,
            user_id=user_id,
            transaction_type=transaction_type,
            expected_amount=parsed_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        frozen_after = (frozen_before + parsed_amount).quantize(TWO_PLACES)
        try:
            account.frozen_balance = frozen_after
            tx = await self._point_repo.create_transaction(
                transaction_no=_generate_transaction_no(),
                idempotency_key=clean_key,
                user_id=user_id,
                operator_id=operator_id,
                transaction_type=transaction_type.value,
                amount=parsed_amount,
                available_before=avail_before,
                available_after=avail_before,
                frozen_before=frozen_before,
                frozen_after=frozen_after,
                reason=reason,
                reference_type=reference_type,
                reference_id=reference_id,
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate idempotency_key detected") from exc
        except Exception:
            await self._session.rollback()
            raise

        return PointOperationResponse(
            transaction=_to_tx_response(tx),
            account=await self._refresh_account_summary(account),
            is_duplicate=False,
        )

    async def release_frozen_points(
        self,
        *,
        user_id: int,
        amount: Decimal | str | int,
        transaction_type: PointTransactionType,
        idempotency_key: str,
        operator_id: int | None = None,
        reason: str | None = None,
        reference_type: str | None = None,
        reference_id: int | None = None,
        credit_earned: bool = False,
        commit: bool = True,
    ) -> PointOperationResponse:
        """Move points from frozen_balance back to the user's available_balance."""
        clean_key = _validate_idempotency_key(idempotency_key)
        parsed_amount = parse_decimal_amount(amount, field_name="amount")
        await self._require_user(user_id, require_active=False)

        account = await self._point_repo.get_account_for_update(user_id)
        dup = await self._check_existing_idempotent(
            idempotency_key=clean_key,
            user_id=user_id,
            transaction_type=transaction_type,
            expected_amount=parsed_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        if frozen_before < parsed_amount:
            raise InsufficientBalanceError(
                "冻结积分不足，无法解冻。",
                details={
                    "frozen_balance": format_points(frozen_before),
                    "requested_amount": format_points(parsed_amount),
                },
            )

        avail_after = (avail_before + parsed_amount).quantize(TWO_PLACES)
        frozen_after = (frozen_before - parsed_amount).quantize(TWO_PLACES)
        try:
            account.available_balance = avail_after
            account.frozen_balance = frozen_after
            if credit_earned:
                account.total_earned = (Decimal(account.total_earned) + parsed_amount).quantize(
                    TWO_PLACES
                )
            tx = await self._point_repo.create_transaction(
                transaction_no=_generate_transaction_no(),
                idempotency_key=clean_key,
                user_id=user_id,
                operator_id=operator_id,
                transaction_type=transaction_type.value,
                amount=parsed_amount,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_after,
                reason=reason,
                reference_type=reference_type,
                reference_id=reference_id,
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate idempotency_key detected") from exc
        except Exception:
            await self._session.rollback()
            raise

        return PointOperationResponse(
            transaction=_to_tx_response(tx),
            account=await self._refresh_account_summary(account),
            is_duplicate=False,
        )

    async def consume_frozen_points(
        self,
        *,
        user_id: int,
        amount: Decimal | str | int,
        transaction_type: PointTransactionType,
        idempotency_key: str,
        operator_id: int | None = None,
        reason: str | None = None,
        reference_type: str | None = None,
        reference_id: int | None = None,
        commit: bool = True,
    ) -> PointOperationResponse:
        """Consume pre-frozen points (e.g. scheduled packet publishing)."""
        clean_key = _validate_idempotency_key(idempotency_key)
        parsed_amount = parse_decimal_amount(amount, field_name="amount")
        await self._require_user(user_id, require_active=False)

        account = await self._point_repo.get_account_for_update(user_id)
        ledger_amount = (-parsed_amount).quantize(TWO_PLACES)
        dup = await self._check_existing_idempotent(
            idempotency_key=clean_key,
            user_id=user_id,
            transaction_type=transaction_type,
            expected_amount=ledger_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        if frozen_before < parsed_amount:
            raise InsufficientBalanceError(
                "冻结积分不足，无法扣减。",
                details={
                    "frozen_balance": format_points(frozen_before),
                    "requested_amount": format_points(parsed_amount),
                },
            )

        frozen_after = (frozen_before - parsed_amount).quantize(TWO_PLACES)
        try:
            account.frozen_balance = frozen_after
            account.total_spent = (Decimal(account.total_spent) + parsed_amount).quantize(
                TWO_PLACES
            )
            tx = await self._point_repo.create_transaction(
                transaction_no=_generate_transaction_no(),
                idempotency_key=clean_key,
                user_id=user_id,
                operator_id=operator_id,
                transaction_type=transaction_type.value,
                amount=ledger_amount,
                available_before=avail_before,
                available_after=avail_before,
                frozen_before=frozen_before,
                frozen_after=frozen_after,
                reason=reason,
                reference_type=reference_type,
                reference_id=reference_id,
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate idempotency_key detected") from exc
        except Exception:
            await self._session.rollback()
            raise

        return PointOperationResponse(
            transaction=_to_tx_response(tx),
            account=await self._refresh_account_summary(account),
            is_duplicate=False,
        )

    async def debit_available_points(
        self,
        *,
        user_id: int,
        amount: Decimal | str | int,
        transaction_type: PointTransactionType,
        idempotency_key: str,
        operator_id: int | None = None,
        reason: str | None = None,
        reference_type: str | None = None,
        reference_id: int | None = None,
        commit: bool = True,
    ) -> PointOperationResponse:
        """Debit available_balance for packet creation or confirmed next round."""
        clean_key = _validate_idempotency_key(idempotency_key)
        parsed_amount = parse_decimal_amount(amount, field_name="amount")
        await self._require_user(user_id, require_active=True)

        account = await self._point_repo.get_account_for_update(user_id)
        ledger_amount = (-parsed_amount).quantize(TWO_PLACES)
        dup = await self._check_existing_idempotent(
            idempotency_key=clean_key,
            user_id=user_id,
            transaction_type=transaction_type,
            expected_amount=ledger_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        if avail_before < parsed_amount:
            raise InsufficientBalanceError(
                "可用积分不足。",
                details={
                    "available_balance": format_points(avail_before),
                    "requested_amount": format_points(parsed_amount),
                },
            )

        avail_after = (avail_before - parsed_amount).quantize(TWO_PLACES)
        try:
            account.available_balance = avail_after
            account.total_spent = (Decimal(account.total_spent) + parsed_amount).quantize(
                TWO_PLACES
            )
            tx = await self._point_repo.create_transaction(
                transaction_no=_generate_transaction_no(),
                idempotency_key=clean_key,
                user_id=user_id,
                operator_id=operator_id,
                transaction_type=transaction_type.value,
                amount=ledger_amount,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_before,
                reason=reason,
                reference_type=reference_type,
                reference_id=reference_id,
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate idempotency_key detected") from exc
        except Exception:
            await self._session.rollback()
            raise

        return PointOperationResponse(
            transaction=_to_tx_response(tx),
            account=await self._refresh_account_summary(account),
            is_duplicate=False,
        )

    async def credit_available_points(
        self,
        *,
        user_id: int,
        amount: Decimal | str | int,
        transaction_type: PointTransactionType,
        idempotency_key: str,
        operator_id: int | None = None,
        reason: str | None = None,
        reference_type: str | None = None,
        reference_id: int | None = None,
        credit_earned: bool = True,
        commit: bool = True,
    ) -> PointOperationResponse:
        """Credit available_balance directly (direct claim, welfare grant, or refund)."""
        clean_key = _validate_idempotency_key(idempotency_key)
        parsed_amount = parse_decimal_amount(amount, field_name="amount")
        await self._require_user(user_id, require_active=False)

        account = await self._point_repo.get_account_for_update(user_id)
        dup = await self._check_existing_idempotent(
            idempotency_key=clean_key,
            user_id=user_id,
            transaction_type=transaction_type,
            expected_amount=parsed_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        avail_after = (avail_before + parsed_amount).quantize(TWO_PLACES)
        try:
            account.available_balance = avail_after
            if credit_earned:
                account.total_earned = (Decimal(account.total_earned) + parsed_amount).quantize(
                    TWO_PLACES
                )
            tx = await self._point_repo.create_transaction(
                transaction_no=_generate_transaction_no(),
                idempotency_key=clean_key,
                user_id=user_id,
                operator_id=operator_id,
                transaction_type=transaction_type.value,
                amount=parsed_amount,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_before,
                reason=reason,
                reference_type=reference_type,
                reference_id=reference_id,
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate idempotency_key detected") from exc
        except Exception:
            await self._session.rollback()
            raise

        return PointOperationResponse(
            transaction=_to_tx_response(tx),
            account=await self._refresh_account_summary(account),
            is_duplicate=False,
        )
