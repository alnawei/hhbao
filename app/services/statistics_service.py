"""Admin-only operational statistics and ledger consistency reconciliation service."""

from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import PermissionDeniedError, ValidationError
from app.repositories.bot_repository import BotRepository
from app.repositories.statistics_repository import StatisticsRepository
from app.schemas.admin import (
    LedgerReconciliationResponse,
    PlatformStatisticsResponse,
    WelfareStatisticsResponse,
)


def _date_bounds_utc(
    start_date: date | None,
    end_date: date | None,
) -> tuple[datetime | None, datetime | None]:
    if start_date is not None and end_date is not None and end_date < start_date:
        raise ValidationError("end_date must be greater than or equal to start_date")
    start_dt = (
        datetime.combine(start_date, time.min, tzinfo=UTC)
        if start_date is not None
        else None
    )
    end_dt = (
        datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=UTC)
        if end_date is not None
        else None
    )
    return start_dt, end_dt


class StatisticsService:
    """Expose platform statistics and ledger reconciliation strictly to active admins."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._bot_repo = BotRepository(session)
        self._stats_repo = StatisticsRepository(session)

    async def _require_active_admin(self, operator_id: int) -> None:
        if not await self._bot_repo.is_active_admin_user_id(operator_id):
            raise PermissionDeniedError("Operator user is not an active platform administrator")

    async def get_platform_statistics(
        self,
        *,
        operator_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
        group_id: int | None = None,
    ) -> PlatformStatisticsResponse:
        await self._require_active_admin(operator_id)
        start_dt, end_dt = _date_bounds_utc(start_date, end_date)
        users = await self._stats_repo.get_user_stats(
            start_dt=start_dt, end_dt=end_dt, group_id=group_id
        )
        packets = await self._stats_repo.get_packet_stats(
            start_dt=start_dt, end_dt=end_dt, group_id=group_id
        )
        rounds = await self._stats_repo.get_round_stats(
            start_dt=start_dt, end_dt=end_dt, group_id=group_id
        )
        groups_overview, group_breakdown = (
            await self._stats_repo.get_group_overview_and_breakdown(
                start_dt=start_dt, end_dt=end_dt, group_id=group_id
            )
        )
        staff = await self._stats_repo.get_staff_overview(
            start_dt=start_dt, end_dt=end_dt, group_id=group_id
        )
        return PlatformStatisticsResponse(
            start_date=start_date,
            end_date=end_date,
            group_id=group_id,
            users=users,
            packets=packets,
            rounds=rounds,
            groups=groups_overview,
            staff=staff,
            group_breakdown=group_breakdown,
        )

    async def get_welfare_statistics(
        self,
        *,
        operator_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
        group_id: int | None = None,
    ) -> WelfareStatisticsResponse:
        await self._require_active_admin(operator_id)
        start_dt, end_dt = _date_bounds_utc(start_date, end_date)
        return await self._stats_repo.get_welfare_stats(
            start_date_obj=start_date,
            end_date_obj=end_date,
            start_dt=start_dt,
            end_dt=end_dt,
            group_id=group_id,
        )

    async def check_ledger_reconciliation(
        self,
        *,
        operator_id: int,
        now: datetime | None = None,
    ) -> LedgerReconciliationResponse:
        await self._require_active_admin(operator_id)
        current_now = (
            now.astimezone(UTC)
            if now is not None and now.tzinfo is not None
            else (now.replace(tzinfo=UTC) if now is not None else datetime.now(UTC))
        )
        return await self._stats_repo.run_ledger_reconciliation(now=current_now)
