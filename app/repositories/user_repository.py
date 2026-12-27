"""Repository for unified users, point account provisioning, activity logs, and read-only histories."""

from decimal import Decimal
from typing import Any

from sqlalchemy import String, cast, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.bot import TelegramGroup
from app.models.enums import ActivityType, UserStatus
from app.models.invitation import InvitationAttribution, InvitationLink
from app.models.packet import RedPacket, RedPacketClaim
from app.models.point import PointAccount
from app.models.round import GiftRound
from app.models.user import User, UserActivityLog
from app.utils.decimal_utils import ZERO


class UserRepository:
    """Data access layer for unified Telegram user identities and read-only queries."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, user_id: int) -> User | None:
        return await self._session.get(User, user_id)

    async def get_by_id_for_update(self, user_id: int) -> User | None:
        stmt = select(User).where(User.id == user_id).with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_telegram_user_id(self, telegram_user_id: int) -> User | None:
        stmt = select(User).where(User.telegram_user_id == telegram_user_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def upsert_from_telegram(
        self,
        *,
        telegram_user_id: int,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        avatar_file_id: str | None = None,
    ) -> tuple[User, PointAccount, bool]:
        """Atomically upsert a Telegram user and ensure a 0.00 PointAccount exists."""
        clean_username = username.lstrip("@").strip() if username else None
        if clean_username == "":
            clean_username = None
        clean_first_name = first_name.strip() if first_name is not None else None
        if clean_first_name == "":
            clean_first_name = None
        clean_last_name = last_name.strip() if last_name is not None else None
        if clean_last_name == "":
            clean_last_name = None

        insert_stmt = pg_insert(User).values(
            telegram_user_id=telegram_user_id,
            username=clean_username,
            first_name=clean_first_name,
            last_name=clean_last_name,
            avatar_file_id=avatar_file_id,
            status=UserStatus.ACTIVE.value,
        )
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[User.telegram_user_id],
            set_={
                "username": insert_stmt.excluded.username,
                "first_name": insert_stmt.excluded.first_name,
                "last_name": insert_stmt.excluded.last_name,
                "avatar_file_id": func.coalesce(
                    insert_stmt.excluded.avatar_file_id,
                    User.avatar_file_id,
                ),
                "last_active_at": func.now(),
                "updated_at": func.now(),
            },
        ).returning(User.id, text("(xmax = 0) AS inserted"))

        row = (await self._session.execute(upsert_stmt)).one()
        user_id = int(row[0])
        created = bool(row[1])

        account_insert = (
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
        await self._session.execute(account_insert)

        user = await self._session.get(User, user_id, populate_existing=True)
        assert user is not None
        account = (
            await self._session.execute(
                select(PointAccount).where(PointAccount.user_id == user_id)
            )
        ).scalar_one()
        return user, account, created

    async def get_with_account(self, user_id: int) -> tuple[User, PointAccount] | None:
        stmt = (
            select(User, PointAccount)
            .outerjoin(PointAccount, PointAccount.user_id == User.id)
            .where(User.id == user_id)
        )
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            return None
        user, account = row[0], row[1]
        if account is None:
            account = await self._ensure_account(user.id)
        return user, account

    async def _ensure_account(self, user_id: int) -> PointAccount:
        await self._session.execute(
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
        return (
            await self._session.execute(
                select(PointAccount).where(PointAccount.user_id == user_id)
            )
        ).scalar_one()

    async def search_users(
        self,
        *,
        query: str | None = None,
        status: UserStatus | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[tuple[User, PointAccount]], int]:
        filters = []
        if status is not None:
            filters.append(User.status == status.value)
        if query is not None and query.strip():
            term = query.strip()
            clean_handle = term.lstrip("@")
            like_pattern = f"%{clean_handle}%"
            clauses = [
                User.username.ilike(like_pattern),
                User.first_name.ilike(like_pattern),
                User.last_name.ilike(like_pattern),
                cast(User.telegram_user_id, String).ilike(f"%{term}%"),
            ]
            if term.isascii() and term.isdigit():
                numeric = int(term)
                clauses.append(User.telegram_user_id == numeric)
                clauses.append(User.id == numeric)
            filters.append(or_(*clauses))

        count_stmt = select(func.count(User.id))
        if filters:
            count_stmt = count_stmt.where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(User, PointAccount)
            .outerjoin(PointAccount, PointAccount.user_id == User.id)
            .order_by(User.id.asc())
            .offset(offset)
            .limit(page_size)
        )
        if filters:
            stmt = stmt.where(*filters)
        rows = (await self._session.execute(stmt)).all()
        results: list[tuple[User, PointAccount]] = []
        for user, account in rows:
            if account is None:
                account = await self._ensure_account(user.id)
            results.append((user, account))
        return results, total

    async def list_users(
        self,
        *,
        status: UserStatus | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[tuple[User, PointAccount]], int]:
        return await self.search_users(query=None, status=status, page=page, page_size=page_size)

    async def get_user_statistics(self) -> dict[str, Any]:
        status_stmt = select(User.status, func.count(User.id)).group_by(User.status)
        counts = {row[0]: int(row[1]) for row in (await self._session.execute(status_stmt)).all()}

        balance_stmt = select(
            func.coalesce(func.sum(PointAccount.available_balance), ZERO),
            func.coalesce(func.sum(PointAccount.frozen_balance), ZERO),
        )
        total_available, total_frozen = (await self._session.execute(balance_stmt)).one()

        active_count = counts.get(UserStatus.ACTIVE.value, 0)
        frozen_count = counts.get(UserStatus.FROZEN.value, 0)
        disabled_count = counts.get(UserStatus.DISABLED.value, 0)
        return {
            "total_users": active_count + frozen_count + disabled_count,
            "active_users": active_count,
            "frozen_users": frozen_count,
            "disabled_users": disabled_count,
            "total_available_points": Decimal(total_available).quantize(Decimal("0.01")),
            "total_frozen_points": Decimal(total_frozen).quantize(Decimal("0.01")),
        }

    async def get_invitation_attribution(
        self, user_id: int
    ) -> tuple[InvitationAttribution, InvitationLink, TelegramGroup] | None:
        stmt = (
            select(InvitationAttribution, InvitationLink, TelegramGroup)
            .join(InvitationLink, InvitationLink.id == InvitationAttribution.source_invite_id)
            .join(TelegramGroup, TelegramGroup.id == InvitationAttribution.group_id)
            .where(InvitationAttribution.user_id == user_id)
        )
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            return None
        return row[0], row[1], row[2]

    async def record_activity(
        self,
        *,
        user_id: int,
        activity_type: ActivityType,
        action_name: str,
        bot_id: int | None = None,
        group_id: int | None = None,
        event_data: dict[str, Any] | None = None,
    ) -> UserActivityLog:
        entry = UserActivityLog(
            user_id=user_id,
            bot_id=bot_id,
            group_id=group_id,
            activity_type=activity_type.value,
            action_name=action_name,
            event_data=event_data,
        )
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def list_sent_packets(
        self,
        user_id: int,
        *,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[tuple[RedPacket, str]], int]:
        count_stmt = select(func.count(RedPacket.id)).where(
            RedPacket.creator_user_id == user_id
        )
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(RedPacket, TelegramGroup.group_name)
            .join(TelegramGroup, TelegramGroup.id == RedPacket.group_id)
            .where(RedPacket.creator_user_id == user_id)
            .order_by(RedPacket.created_at.desc(), RedPacket.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        rows = [(row[0], str(row[1])) for row in (await self._session.execute(stmt)).all()]
        return rows, total

    async def list_claimed_packets(
        self,
        user_id: int,
        *,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[tuple[RedPacketClaim, RedPacket, str]], int]:
        count_stmt = select(func.count(RedPacketClaim.id)).where(
            RedPacketClaim.user_id == user_id
        )
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(RedPacketClaim, RedPacket, TelegramGroup.group_name)
            .join(RedPacket, RedPacket.id == RedPacketClaim.packet_id)
            .join(TelegramGroup, TelegramGroup.id == RedPacket.group_id)
            .where(RedPacketClaim.user_id == user_id)
            .order_by(RedPacketClaim.claimed_at.desc(), RedPacketClaim.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        rows = [
            (row[0], row[1], str(row[2])) for row in (await self._session.execute(stmt)).all()
        ]
        return rows, total

    async def list_user_rounds(
        self,
        user_id: int,
        *,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[
        list[tuple[RedPacketClaim, GiftRound, str, int | None, str | None]],
        int,
    ]:
        count_stmt = select(func.count(RedPacketClaim.id)).where(
            RedPacketClaim.user_id == user_id,
            RedPacketClaim.round_id.is_not(None),
        )
        total = int((await self._session.execute(count_stmt)).scalar_one())

        best_claim = aliased(RedPacketClaim)
        best_user = aliased(User)
        offset = (page - 1) * page_size
        stmt = (
            select(
                RedPacketClaim,
                GiftRound,
                TelegramGroup.group_name,
                best_user.telegram_user_id,
                best_claim.first_name_snapshot,
            )
            .join(GiftRound, GiftRound.id == RedPacketClaim.round_id)
            .join(TelegramGroup, TelegramGroup.id == GiftRound.group_id)
            .outerjoin(best_claim, best_claim.id == GiftRound.best_claim_id)
            .outerjoin(best_user, best_user.id == GiftRound.best_user_id)
            .where(
                RedPacketClaim.user_id == user_id,
                RedPacketClaim.round_id.is_not(None),
            )
            .order_by(RedPacketClaim.claimed_at.desc(), RedPacketClaim.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        rows = [
            (
                row[0],
                row[1],
                str(row[2]),
                int(row[3]) if row[3] is not None else None,
                str(row[4]) if row[4] is not None else None,
            )
            for row in (await self._session.execute(stmt)).all()
        ]
        return rows, total
