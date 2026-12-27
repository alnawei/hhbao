"""Repository for unified point accounts and append-only point transaction ledger."""

from collections.abc import Sequence
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.point import PointAccount, PointTransaction
from app.utils.decimal_utils import ZERO


class PointRepository:
    """Data access layer enforcing SELECT ... FOR UPDATE locking on point accounts."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def ensure_account(self, user_id: int) -> None:
        stmt = (
            pg_insert(PointAccount)
            .values(
                user_id=user_id,
                available_balance=ZERO,
                frozen_balance=ZERO,
                total_earned=ZERO,
                total_spent=ZERO,
            )
            .on_conflict_do_nothing(index_elements=[PointAccount.user_id])
        )
        await self._session.execute(stmt)

    async def get_account_by_user_id(self, user_id: int) -> PointAccount | None:
        stmt = select(PointAccount).where(PointAccount.user_id == user_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_account_for_update(self, user_id: int) -> PointAccount:
        """Lock and return a user's PointAccount inside the active DB transaction."""
        stmt = select(PointAccount).where(PointAccount.user_id == user_id).with_for_update()
        account = (await self._session.execute(stmt)).scalar_one_or_none()
        if account is None:
            await self.ensure_account(user_id)
            account = (await self._session.execute(stmt)).scalar_one()
        return account

    async def get_transaction_by_idempotency_key(
        self, idempotency_key: str
    ) -> PointTransaction | None:
        stmt = select(PointTransaction).where(
            PointTransaction.idempotency_key == idempotency_key
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_transaction(
        self,
        *,
        transaction_no: str,
        idempotency_key: str,
        user_id: int,
        transaction_type: str,
        amount: Decimal,
        available_before: Decimal,
        available_after: Decimal,
        frozen_before: Decimal,
        frozen_after: Decimal,
        operator_id: int | None = None,
        reason: str | None = None,
        reference_type: str | None = None,
        reference_id: int | None = None,
    ) -> PointTransaction:
        tx = PointTransaction(
            transaction_no=transaction_no,
            idempotency_key=idempotency_key,
            user_id=user_id,
            operator_id=operator_id,
            transaction_type=transaction_type,
            amount=amount,
            available_before=available_before,
            available_after=available_after,
            frozen_before=frozen_before,
            frozen_after=frozen_after,
            reason=reason,
            reference_type=reference_type,
            reference_id=reference_id,
        )
        self._session.add(tx)
        await self._session.flush()
        return tx

    async def list_transactions(
        self,
        user_id: int,
        *,
        transaction_types: Sequence[str] | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[PointTransaction], int]:
        filters = [PointTransaction.user_id == user_id]
        if transaction_types is not None:
            filters.append(PointTransaction.transaction_type.in_(tuple(transaction_types)))

        count_stmt = select(func.count(PointTransaction.id)).where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(PointTransaction)
            .where(*filters)
            .order_by(PointTransaction.created_at.desc(), PointTransaction.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        items = list((await self._session.execute(stmt)).scalars().all())
        return items, total
