"""Repository for independent staff_fund_accounts and append-only staff_fund_records."""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import StaffStatus
from app.models.staff import StaffFundAccount, StaffFundRecord, StaffMember
from app.utils.decimal_utils import ZERO


class StaffFundRepository:
    """Data access layer for staff gift fund accounts and immutable records."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_active_staff_by_user_id(self, user_id: int) -> StaffMember | None:
        stmt = select(StaffMember).where(
            StaffMember.user_id == user_id,
            StaffMember.staff_status == StaffStatus.ACTIVE.value,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_staff_by_id(self, staff_id: int) -> StaffMember | None:
        return await self._session.get(StaffMember, staff_id)

    async def ensure_fund_account(self, staff_id: int) -> StaffFundAccount:
        stmt = (
            pg_insert(StaffFundAccount)
            .values(
                staff_id=staff_id,
                available_balance=ZERO,
                frozen_balance=ZERO,
            )
            .on_conflict_do_nothing(index_elements=[StaffFundAccount.staff_id])
        )
        await self._session.execute(stmt)
        account = await self.get_account_by_staff_id(staff_id)
        assert account is not None
        return account

    async def get_account_by_staff_id(self, staff_id: int) -> StaffFundAccount | None:
        stmt = select(StaffFundAccount).where(StaffFundAccount.staff_id == staff_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_account_by_id(self, account_id: int) -> StaffFundAccount | None:
        return await self._session.get(StaffFundAccount, account_id)

    async def get_account_for_update_by_staff_id(self, staff_id: int) -> StaffFundAccount:
        stmt = (
            select(StaffFundAccount)
            .where(StaffFundAccount.staff_id == staff_id)
            .with_for_update()
        )
        account = (await self._session.execute(stmt)).scalar_one_or_none()
        if account is None:
            await self.ensure_fund_account(staff_id)
            account = (await self._session.execute(stmt)).scalar_one()
        return account

    async def get_account_for_update_by_id(self, account_id: int) -> StaffFundAccount | None:
        stmt = (
            select(StaffFundAccount)
            .where(StaffFundAccount.id == account_id)
            .with_for_update()
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_record_by_idempotency_key(
        self, idempotency_key: str
    ) -> StaffFundRecord | None:
        stmt = select(StaffFundRecord).where(
            StaffFundRecord.idempotency_key == idempotency_key
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_record(
        self,
        *,
        record_no: str,
        idempotency_key: str,
        fund_account_id: int,
        staff_id: int,
        record_type: str,
        amount: Decimal,
        available_before: Decimal,
        available_after: Decimal,
        frozen_before: Decimal,
        frozen_after: Decimal,
        operator_id: int | None = None,
        reference_type: str | None = None,
        reference_id: int | None = None,
        reason: str | None = None,
    ) -> StaffFundRecord:
        record = StaffFundRecord(
            record_no=record_no,
            idempotency_key=idempotency_key,
            fund_account_id=fund_account_id,
            staff_id=staff_id,
            operator_id=operator_id,
            record_type=record_type,
            amount=amount,
            available_before=available_before,
            available_after=available_after,
            frozen_before=frozen_before,
            frozen_after=frozen_after,
            reference_type=reference_type,
            reference_id=reference_id,
            reason=reason,
        )
        self._session.add(record)
        await self._session.flush()
        return record

    async def list_records(
        self,
        staff_id: int,
        *,
        record_type: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[StaffFundRecord], int]:
        from sqlalchemy import func

        filters = [StaffFundRecord.staff_id == staff_id]
        if record_type is not None:
            filters.append(StaffFundRecord.record_type == record_type)

        count_stmt = select(func.count(StaffFundRecord.id)).where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(StaffFundRecord)
            .where(*filters)
            .order_by(StaffFundRecord.created_at.desc(), StaffFundRecord.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        return rows, total
