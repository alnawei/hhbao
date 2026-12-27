"""Atomic, idempotent service for independent staff gift fund accounts."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
import secrets
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    IdempotencyConflictError,
    InsufficientBalanceError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.models.enums import StaffFundRecordType
from app.models.staff import StaffFundAccount, StaffFundRecord
from app.repositories.audit_repository import AuditRepository
from app.repositories.bot_repository import BotRepository
from app.repositories.staff_fund_repository import StaffFundRepository
from app.schemas.staff import (
    StaffFundAccountSummary,
    StaffFundRecordItem,
    StaffFundRecordListResponse,
)
from app.utils.decimal_utils import TWO_PLACES, format_points, parse_decimal_amount


def _generate_record_no() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return f"SFR{stamp}{secrets.token_hex(6).upper()}"


def _validate_key(idempotency_key: str) -> str:
    clean = idempotency_key.strip()
    if not clean:
        raise ValidationError("idempotency_key is required")
    if len(clean) > 100:
        raise ValidationError("idempotency_key must be at most 100 characters")
    return clean


@dataclass
class StaffFundOperationResult:
    """Result wrapper for atomic staff fund mutations."""

    record: StaffFundRecord
    account: StaffFundAccount
    is_duplicate: bool = False


class StaffFundService:
    """Manage staff gift fund accounts (never accepts user frozen points)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repo = StaffFundRepository(session)
        self._bot_repo = BotRepository(session)
        self._audit_repo = AuditRepository(session)

    async def _require_active_admin(self, operator_id: int) -> None:
        if not await self._bot_repo.is_active_admin_user_id(operator_id):
            raise PermissionDeniedError("Operator user is not an active platform administrator")

    async def _check_duplicate(
        self,
        *,
        idempotency_key: str,
        fund_account_id: int,
        record_type: StaffFundRecordType,
        expected_amount: Decimal,
        account: StaffFundAccount,
    ) -> StaffFundOperationResult | None:
        existing = await self._repo.get_record_by_idempotency_key(idempotency_key)
        if existing is None:
            return None
        if (
            existing.fund_account_id != fund_account_id
            or existing.record_type != record_type.value
            or Decimal(existing.amount).quantize(TWO_PLACES) != expected_amount
        ):
            raise IdempotencyConflictError(
                "idempotency_key already used for a different staff fund operation",
                details={"idempotency_key": idempotency_key},
            )
        return StaffFundOperationResult(record=existing, account=account, is_duplicate=True)

    async def _refresh_updated_at(self, account: StaffFundAccount) -> None:
        await self._session.refresh(account, attribute_names=["updated_at"])

    async def allocate_funds(
        self,
        *,
        staff_id: int,
        amount: Decimal | str | int,
        operator_id: int,
        reason: str,
        idempotency_key: str,
        source_info: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> StaffFundOperationResult:
        """Allocate funds from platform administration into a staff gift fund account."""
        await self._require_active_admin(operator_id)
        clean_key = _validate_key(idempotency_key)
        parsed = parse_decimal_amount(amount, field_name="amount")
        clean_reason = reason.strip() or "管理员划拨礼包资金"
        staff = await self._repo.get_staff_by_id(staff_id)
        if staff is None:
            raise NotFoundError(f"Staff {staff_id} not found")

        account = await self._repo.get_account_for_update_by_staff_id(staff_id)
        dup = await self._check_duplicate(
            idempotency_key=clean_key,
            fund_account_id=account.id,
            record_type=StaffFundRecordType.ADMIN_ALLOCATE,
            expected_amount=parsed,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        avail_after = (avail_before + parsed).quantize(TWO_PLACES)
        try:
            account.available_balance = avail_after
            rec = await self._repo.create_record(
                record_no=_generate_record_no(),
                idempotency_key=clean_key,
                fund_account_id=account.id,
                staff_id=staff_id,
                operator_id=operator_id,
                record_type=StaffFundRecordType.ADMIN_ALLOCATE.value,
                amount=parsed,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_before,
                reference_type="ADMIN_ALLOCATE",
                reference_id=staff_id,
                reason=clean_reason,
            )
            await self._audit_repo.record(
                action_type="STAFF_FUND_ALLOCATE",
                target_type="staff_fund_account",
                target_id=account.id,
                operator_id=operator_id,
                before_data={"available_balance": format_points(avail_before)},
                after_data={
                    "available_balance": format_points(avail_after),
                    "amount": format_points(parsed),
                    "record_id": rec.id,
                    "reason": clean_reason,
                },
                source_info=source_info,
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate staff fund idempotency_key") from exc
        except Exception:
            await self._session.rollback()
            raise

        await self._refresh_updated_at(account)
        return StaffFundOperationResult(record=rec, account=account, is_duplicate=False)

    async def debit_for_packet_create(
        self,
        *,
        staff_id: int,
        amount: Decimal | str | int,
        idempotency_key: str,
        reference_id: int,
        reason: str | None = None,
        commit: bool = True,
    ) -> StaffFundOperationResult:
        """Debit staff gift fund available_balance when creating an immediate normal packet."""
        clean_key = _validate_key(idempotency_key)
        parsed = parse_decimal_amount(amount, field_name="amount")
        ledger_amount = (-parsed).quantize(TWO_PLACES)
        account = await self._repo.get_account_for_update_by_staff_id(staff_id)
        dup = await self._check_duplicate(
            idempotency_key=clean_key,
            fund_account_id=account.id,
            record_type=StaffFundRecordType.PACKET_CREATE,
            expected_amount=ledger_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        if avail_before < parsed:
            raise InsufficientBalanceError(
                "工作人员礼包资金账户可用余额不足。",
                details={
                    "available_balance": format_points(avail_before),
                    "requested_amount": format_points(parsed),
                },
            )
        avail_after = (avail_before - parsed).quantize(TWO_PLACES)
        try:
            account.available_balance = avail_after
            rec = await self._repo.create_record(
                record_no=_generate_record_no(),
                idempotency_key=clean_key,
                fund_account_id=account.id,
                staff_id=staff_id,
                record_type=StaffFundRecordType.PACKET_CREATE.value,
                amount=ledger_amount,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_before,
                reference_type="RED_PACKET",
                reference_id=reference_id,
                reason=reason or "工作人员普通红包扣款",
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate staff fund idempotency_key") from exc
        except Exception:
            await self._session.rollback()
            raise

        await self._refresh_updated_at(account)
        return StaffFundOperationResult(record=rec, account=account, is_duplicate=False)

    async def freeze_for_scheduled_packet(
        self,
        *,
        staff_id: int,
        amount: Decimal | str | int,
        idempotency_key: str,
        reference_id: int,
        reason: str | None = None,
        commit: bool = True,
    ) -> StaffFundOperationResult:
        """Pre-freeze staff gift fund balance when creating a scheduled normal packet."""
        clean_key = _validate_key(idempotency_key)
        parsed = parse_decimal_amount(amount, field_name="amount")
        ledger_amount = (-parsed).quantize(TWO_PLACES)
        account = await self._repo.get_account_for_update_by_staff_id(staff_id)
        dup = await self._check_duplicate(
            idempotency_key=clean_key,
            fund_account_id=account.id,
            record_type=StaffFundRecordType.SCHEDULED_PACKET_FREEZE,
            expected_amount=ledger_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        if avail_before < parsed:
            raise InsufficientBalanceError(
                "工作人员礼包资金账户可用余额不足，无法预冻结。",
                details={
                    "available_balance": format_points(avail_before),
                    "requested_amount": format_points(parsed),
                },
            )
        avail_after = (avail_before - parsed).quantize(TWO_PLACES)
        frozen_after = (frozen_before + parsed).quantize(TWO_PLACES)
        try:
            account.available_balance = avail_after
            account.frozen_balance = frozen_after
            rec = await self._repo.create_record(
                record_no=_generate_record_no(),
                idempotency_key=clean_key,
                fund_account_id=account.id,
                staff_id=staff_id,
                record_type=StaffFundRecordType.SCHEDULED_PACKET_FREEZE.value,
                amount=ledger_amount,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_after,
                reference_type="RED_PACKET",
                reference_id=reference_id,
                reason=reason or "定时礼包预冻结资金",
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate staff fund idempotency_key") from exc
        except Exception:
            await self._session.rollback()
            raise

        await self._refresh_updated_at(account)
        return StaffFundOperationResult(record=rec, account=account, is_duplicate=False)

    async def consume_scheduled_freeze(
        self,
        *,
        fund_account_id: int,
        amount: Decimal | str | int,
        idempotency_key: str,
        reference_id: int,
        reason: str | None = None,
        commit: bool = True,
    ) -> StaffFundOperationResult:
        """Consume pre-frozen staff gift fund balance when scheduled packet publishes."""
        clean_key = _validate_key(idempotency_key)
        parsed = parse_decimal_amount(amount, field_name="amount")
        ledger_amount = (-parsed).quantize(TWO_PLACES)
        account = await self._repo.get_account_for_update_by_id(fund_account_id)
        if account is None:
            raise NotFoundError(f"Staff fund account {fund_account_id} not found")
        dup = await self._check_duplicate(
            idempotency_key=clean_key,
            fund_account_id=account.id,
            record_type=StaffFundRecordType.SCHEDULED_PACKET_PUBLISH,
            expected_amount=ledger_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        if frozen_before < parsed:
            raise InsufficientBalanceError("工作人员礼包资金账户冻结余额不足。")
        frozen_after = (frozen_before - parsed).quantize(TWO_PLACES)
        try:
            account.frozen_balance = frozen_after
            rec = await self._repo.create_record(
                record_no=_generate_record_no(),
                idempotency_key=clean_key,
                fund_account_id=account.id,
                staff_id=account.staff_id,
                record_type=StaffFundRecordType.SCHEDULED_PACKET_PUBLISH.value,
                amount=ledger_amount,
                available_before=avail_before,
                available_after=avail_before,
                frozen_before=frozen_before,
                frozen_after=frozen_after,
                reference_type="RED_PACKET",
                reference_id=reference_id,
                reason=reason or "定时礼包发布扣除预冻结资金",
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate staff fund idempotency_key") from exc
        except Exception:
            await self._session.rollback()
            raise

        await self._refresh_updated_at(account)
        return StaffFundOperationResult(record=rec, account=account, is_duplicate=False)

    async def refund_scheduled_freeze(
        self,
        *,
        fund_account_id: int,
        amount: Decimal | str | int,
        idempotency_key: str,
        reference_id: int,
        reason: str | None = None,
        commit: bool = True,
    ) -> StaffFundOperationResult:
        """Unfreeze scheduled packet funds back to staff gift fund available_balance."""
        clean_key = _validate_key(idempotency_key)
        parsed = parse_decimal_amount(amount, field_name="amount")
        account = await self._repo.get_account_for_update_by_id(fund_account_id)
        if account is None:
            raise NotFoundError(f"Staff fund account {fund_account_id} not found")
        dup = await self._check_duplicate(
            idempotency_key=clean_key,
            fund_account_id=account.id,
            record_type=StaffFundRecordType.SCHEDULED_PACKET_CANCEL_REFUND,
            expected_amount=parsed,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        if frozen_before < parsed:
            raise InsufficientBalanceError("工作人员礼包资金账户冻结余额不足。")
        avail_after = (avail_before + parsed).quantize(TWO_PLACES)
        frozen_after = (frozen_before - parsed).quantize(TWO_PLACES)
        try:
            account.available_balance = avail_after
            account.frozen_balance = frozen_after
            rec = await self._repo.create_record(
                record_no=_generate_record_no(),
                idempotency_key=clean_key,
                fund_account_id=account.id,
                staff_id=account.staff_id,
                record_type=StaffFundRecordType.SCHEDULED_PACKET_CANCEL_REFUND.value,
                amount=parsed,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_after,
                reference_type="RED_PACKET",
                reference_id=reference_id,
                reason=reason or "定时礼包取消或发布失败解冻退回",
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate staff fund idempotency_key") from exc
        except Exception:
            await self._session.rollback()
            raise

        await self._refresh_updated_at(account)
        return StaffFundOperationResult(record=rec, account=account, is_duplicate=False)

    async def refund_packet(
        self,
        *,
        fund_account_id: int,
        amount: Decimal | str | int,
        idempotency_key: str,
        reference_id: int,
        reason: str | None = None,
        commit: bool = True,
    ) -> StaffFundOperationResult:
        """Refund publish-failed or expired unclaimed packet balance to staff gift fund."""
        clean_key = _validate_key(idempotency_key)
        parsed = parse_decimal_amount(amount, field_name="amount")
        account = await self._repo.get_account_for_update_by_id(fund_account_id)
        if account is None:
            raise NotFoundError(f"Staff fund account {fund_account_id} not found")
        dup = await self._check_duplicate(
            idempotency_key=clean_key,
            fund_account_id=account.id,
            record_type=StaffFundRecordType.PACKET_REFUND,
            expected_amount=parsed,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        avail_after = (avail_before + parsed).quantize(TWO_PLACES)
        try:
            account.available_balance = avail_after
            rec = await self._repo.create_record(
                record_no=_generate_record_no(),
                idempotency_key=clean_key,
                fund_account_id=account.id,
                staff_id=account.staff_id,
                record_type=StaffFundRecordType.PACKET_REFUND.value,
                amount=parsed,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_before,
                reference_type="RED_PACKET",
                reference_id=reference_id,
                reason=reason or "红包退款退回工作人员礼包资金账户",
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate staff fund idempotency_key") from exc
        except Exception:
            await self._session.rollback()
            raise

        await self._refresh_updated_at(account)
        return StaffFundOperationResult(record=rec, account=account, is_duplicate=False)

    async def return_round_unclaimed(
        self,
        *,
        staff_id: int,
        amount: Decimal | str | int,
        idempotency_key: str,
        reference_id: int,
        reason: str | None = None,
        commit: bool = True,
    ) -> StaffFundOperationResult:
        """Return unclaimed gift round balance to staff gift fund available_balance."""
        clean_key = _validate_key(idempotency_key)
        parsed = parse_decimal_amount(amount, field_name="amount")
        account = await self._repo.get_account_for_update_by_staff_id(staff_id)
        dup = await self._check_duplicate(
            idempotency_key=clean_key,
            fund_account_id=account.id,
            record_type=StaffFundRecordType.ROUND_UNCLAIMED_RETURN,
            expected_amount=parsed,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        avail_after = (avail_before + parsed).quantize(TWO_PLACES)
        try:
            account.available_balance = avail_after
            rec = await self._repo.create_record(
                record_no=_generate_record_no(),
                idempotency_key=clean_key,
                fund_account_id=account.id,
                staff_id=account.staff_id,
                record_type=StaffFundRecordType.ROUND_UNCLAIMED_RETURN.value,
                amount=parsed,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_before,
                reference_type="GIFT_ROUND",
                reference_id=reference_id,
                reason=reason or "礼包轮次未领取余额退回工作人员礼包资金账户",
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate staff fund idempotency_key") from exc
        except Exception:
            await self._session.rollback()
            raise

        await self._refresh_updated_at(account)
        return StaffFundOperationResult(record=rec, account=account, is_duplicate=False)

    async def reclaim_funds(
        self,
        *,
        staff_id: int,
        amount: Decimal | str | int,
        operator_id: int,
        reason: str,
        idempotency_key: str,
        source_info: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> StaffFundOperationResult:
        """Reclaim available funds from a staff gift fund account (never touches frozen balance)."""
        await self._require_active_admin(operator_id)
        clean_key = _validate_key(idempotency_key)
        parsed = parse_decimal_amount(amount, field_name="amount")
        clean_reason = reason.strip()
        if not clean_reason:
            raise ValidationError("回收原因不能为空。")
        staff = await self._repo.get_staff_by_id(staff_id)
        if staff is None:
            raise NotFoundError(f"Staff {staff_id} not found")

        ledger_amount = (-parsed).quantize(TWO_PLACES)
        account = await self._repo.get_account_for_update_by_staff_id(staff_id)
        dup = await self._check_duplicate(
            idempotency_key=clean_key,
            fund_account_id=account.id,
            record_type=StaffFundRecordType.ADMIN_RECLAIM,
            expected_amount=ledger_amount,
            account=account,
        )
        if dup is not None:
            return dup

        avail_before = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen_before = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        if avail_before < parsed:
            raise InsufficientBalanceError(
                "工作人员礼包资金账户可用余额不足，严禁回收冻结资金。",
                details={
                    "available_balance": format_points(avail_before),
                    "frozen_balance": format_points(frozen_before),
                    "requested_amount": format_points(parsed),
                },
            )
        avail_after = (avail_before - parsed).quantize(TWO_PLACES)
        try:
            account.available_balance = avail_after
            rec = await self._repo.create_record(
                record_no=_generate_record_no(),
                idempotency_key=clean_key,
                fund_account_id=account.id,
                staff_id=staff_id,
                operator_id=operator_id,
                record_type=StaffFundRecordType.ADMIN_RECLAIM.value,
                amount=ledger_amount,
                available_before=avail_before,
                available_after=avail_after,
                frozen_before=frozen_before,
                frozen_after=frozen_before,
                reference_type="ADMIN_RECLAIM",
                reference_id=staff_id,
                reason=clean_reason,
            )
            await self._audit_repo.record(
                action_type="STAFF_FUND_RECLAIM",
                target_type="staff_fund_account",
                target_id=account.id,
                operator_id=operator_id,
                before_data={"available_balance": format_points(avail_before)},
                after_data={
                    "available_balance": format_points(avail_after),
                    "amount": format_points(ledger_amount),
                    "record_id": rec.id,
                    "reason": clean_reason,
                },
                source_info=source_info,
            )
            if commit:
                await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise IdempotencyConflictError("Duplicate staff fund idempotency_key") from exc
        except Exception:
            await self._session.rollback()
            raise

        await self._refresh_updated_at(account)
        return StaffFundOperationResult(record=rec, account=account, is_duplicate=False)

    async def get_account_summary(self, staff_id: int) -> StaffFundAccountSummary:
        """Return 2-decimal summary of a staff member's independent gift fund account."""
        staff = await self._repo.get_staff_by_id(staff_id)
        if staff is None:
            raise NotFoundError(f"Staff {staff_id} not found")
        account = await self._repo.ensure_fund_account(staff_id)
        await self._session.commit()
        await self._refresh_updated_at(account)
        avail = Decimal(account.available_balance).quantize(TWO_PLACES)
        frozen = Decimal(account.frozen_balance).quantize(TWO_PLACES)
        return StaffFundAccountSummary(
            fund_account_id=account.id,
            staff_id=staff_id,
            available_balance=avail,
            frozen_balance=frozen,
            total_balance=(avail + frozen).quantize(TWO_PLACES),
            updated_at=account.updated_at,
        )

    async def list_records(
        self,
        staff_id: int,
        *,
        record_type: StaffFundRecordType | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> StaffFundRecordListResponse:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1 or page_size > 100:
            raise ValidationError("page_size must be between 1 and 100")
        if await self._repo.get_staff_by_id(staff_id) is None:
            raise NotFoundError(f"Staff {staff_id} not found")
        rows, total = await self._repo.list_records(
            staff_id,
            record_type=record_type.value if record_type is not None else None,
            page=page,
            page_size=page_size,
        )
        return StaffFundRecordListResponse(
            items=[StaffFundRecordItem.model_validate(r) for r in rows],
            total=total,
            page=page,
            page_size=page_size,
        )


