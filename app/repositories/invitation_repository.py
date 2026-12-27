"""Repository for invitation links, visits, immutable first-touch attributions, and separated stats."""

from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bot import TelegramBot, TelegramGroup
from app.models.enums import InviteLinkStatus
from app.models.invitation import InvitationAttribution, InvitationLink, InvitationVisit
from app.models.staff import StaffMember
from app.models.user import User


class InvitationRepository:
    """Data access layer for Phase 6 invitation links, visit logs, and first-touch attributions."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_link_by_id(self, link_id: int) -> InvitationLink | None:
        return await self._session.get(InvitationLink, link_id)

    async def get_link_by_code(self, invite_code: str) -> InvitationLink | None:
        stmt = select(InvitationLink).where(InvitationLink.invite_code == invite_code)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_active_link_for_scope(
        self, staff_id: int, bot_id: int, group_id: int
    ) -> InvitationLink | None:
        stmt = select(InvitationLink).where(
            InvitationLink.staff_id == staff_id,
            InvitationLink.bot_id == bot_id,
            InvitationLink.group_id == group_id,
            InvitationLink.status == InviteLinkStatus.ACTIVE.value,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_link(
        self,
        *,
        staff_id: int,
        bot_id: int,
        group_id: int,
        invite_code: str,
    ) -> InvitationLink:
        link = InvitationLink(
            staff_id=staff_id,
            bot_id=bot_id,
            group_id=group_id,
            invite_code=invite_code,
            status=InviteLinkStatus.ACTIVE.value,
        )
        self._session.add(link)
        await self._session.flush()
        return link

    async def deactivate_links_for_staff(self, staff_id: int) -> int:
        stmt = (
            update(InvitationLink)
            .where(
                InvitationLink.staff_id == staff_id,
                InvitationLink.status == InviteLinkStatus.ACTIVE.value,
            )
            .values(status=InviteLinkStatus.INACTIVE.value)
        )
        result = await self._session.execute(stmt)
        return int(result.rowcount or 0)

    async def get_link_detail_row(
        self, link_id: int
    ) -> tuple[InvitationLink, StaffMember, TelegramBot, TelegramGroup, int, int] | None:
        stmt = (
            select(InvitationLink, StaffMember, TelegramBot, TelegramGroup)
            .join(StaffMember, StaffMember.id == InvitationLink.staff_id)
            .join(TelegramBot, TelegramBot.id == InvitationLink.bot_id)
            .join(TelegramGroup, TelegramGroup.id == InvitationLink.group_id)
            .where(InvitationLink.id == link_id)
        )
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            return None
        visits = int(
            (
                await self._session.execute(
                    select(func.count(InvitationVisit.id)).where(
                        InvitationVisit.invite_link_id == link_id
                    )
                )
            ).scalar_one()
        )
        attrs = int(
            (
                await self._session.execute(
                    select(func.count(InvitationAttribution.id)).where(
                        InvitationAttribution.source_invite_id == link_id
                    )
                )
            ).scalar_one()
        )
        return row[0], row[1], row[2], row[3], visits, attrs

    async def list_links(
        self,
        *,
        staff_id: int | None = None,
        bot_id: int | None = None,
        group_id: int | None = None,
        status: InviteLinkStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[
        list[tuple[InvitationLink, StaffMember, TelegramBot, TelegramGroup, int, int]],
        int,
    ]:
        filters = []
        if staff_id is not None:
            filters.append(InvitationLink.staff_id == staff_id)
        if bot_id is not None:
            filters.append(InvitationLink.bot_id == bot_id)
        if group_id is not None:
            filters.append(InvitationLink.group_id == group_id)
        if status is not None:
            filters.append(InvitationLink.status == status.value)

        count_stmt = select(func.count(InvitationLink.id))
        if filters:
            count_stmt = count_stmt.where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(InvitationLink, StaffMember, TelegramBot, TelegramGroup)
            .join(StaffMember, StaffMember.id == InvitationLink.staff_id)
            .join(TelegramBot, TelegramBot.id == InvitationLink.bot_id)
            .join(TelegramGroup, TelegramGroup.id == InvitationLink.group_id)
            .order_by(InvitationLink.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        if filters:
            stmt = stmt.where(*filters)
        base_rows = (await self._session.execute(stmt)).all()
        if not base_rows:
            return [], total

        link_ids = [r[0].id for r in base_rows]
        visit_counts = dict(
            (
                await self._session.execute(
                    select(InvitationVisit.invite_link_id, func.count(InvitationVisit.id))
                    .where(InvitationVisit.invite_link_id.in_(link_ids))
                    .group_by(InvitationVisit.invite_link_id)
                )
            ).all()
        )
        attr_counts = dict(
            (
                await self._session.execute(
                    select(
                        InvitationAttribution.source_invite_id,
                        func.count(InvitationAttribution.id),
                    )
                    .where(InvitationAttribution.source_invite_id.in_(link_ids))
                    .group_by(InvitationAttribution.source_invite_id)
                )
            ).all()
        )
        enriched = [
            (
                r[0],
                r[1],
                r[2],
                r[3],
                int(visit_counts.get(r[0].id, 0)),
                int(attr_counts.get(r[0].id, 0)),
            )
            for r in base_rows
        ]
        return enriched, total

    async def create_visit(
        self,
        *,
        invite_link_id: int,
        staff_id: int,
        bot_id: int,
        group_id: int,
        visitor_telegram_user_id: int,
        visited_at: datetime,
    ) -> InvitationVisit:
        visit = InvitationVisit(
            invite_link_id=invite_link_id,
            staff_id=staff_id,
            bot_id=bot_id,
            group_id=group_id,
            visitor_telegram_user_id=visitor_telegram_user_id,
            visited_at=visited_at,
        )
        self._session.add(visit)
        await self._session.flush()
        return visit

    async def get_attribution_by_user_id(
        self, user_id: int
    ) -> InvitationAttribution | None:
        stmt = select(InvitationAttribution).where(InvitationAttribution.user_id == user_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_attribution_once(
        self,
        *,
        user_id: int,
        staff_id: int,
        bot_id: int,
        group_id: int,
        source_invite_id: int,
        attributed_at: datetime,
    ) -> tuple[InvitationAttribution, bool]:
        """Atomically record permanent first valid attribution (ON CONFLICT user_id DO NOTHING)."""
        insert_stmt = (
            pg_insert(InvitationAttribution)
            .values(
                user_id=user_id,
                staff_id=staff_id,
                bot_id=bot_id,
                group_id=group_id,
                source_invite_id=source_invite_id,
                attributed_at=attributed_at,
            )
            .on_conflict_do_nothing(index_elements=[InvitationAttribution.user_id])
            .returning(InvitationAttribution.id)
        )
        inserted_id = (await self._session.execute(insert_stmt)).scalar_one_or_none()
        if inserted_id is not None:
            row = await self._session.get(InvitationAttribution, int(inserted_id))
            assert row is not None
            return row, True
        existing = await self.get_attribution_by_user_id(user_id)
        assert existing is not None
        return existing, False

    async def list_attributions(
        self,
        *,
        staff_id: int | None = None,
        bot_id: int | None = None,
        group_id: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[
        list[tuple[InvitationAttribution, User, TelegramGroup, InvitationLink]],
        int,
    ]:
        filters = []
        if staff_id is not None:
            filters.append(InvitationAttribution.staff_id == staff_id)
        if bot_id is not None:
            filters.append(InvitationAttribution.bot_id == bot_id)
        if group_id is not None:
            filters.append(InvitationAttribution.group_id == group_id)

        count_stmt = select(func.count(InvitationAttribution.id))
        if filters:
            count_stmt = count_stmt.where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = (
            select(InvitationAttribution, User, TelegramGroup, InvitationLink)
            .join(User, User.id == InvitationAttribution.user_id)
            .join(TelegramGroup, TelegramGroup.id == InvitationAttribution.group_id)
            .join(InvitationLink, InvitationLink.id == InvitationAttribution.source_invite_id)
            .order_by(InvitationAttribution.attributed_at.desc(), InvitationAttribution.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        if filters:
            stmt = stmt.where(*filters)
        rows = [(r[0], r[1], r[2], r[3]) for r in (await self._session.execute(stmt)).all()]
        return rows, total

    async def get_link_statistics(
        self,
        *,
        staff_id: int | None = None,
        bot_id: int | None = None,
        group_id: int | None = None,
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
    ) -> list[tuple[InvitationLink, TelegramBot, TelegramGroup, int, int]]:
        link_filters = []
        if staff_id is not None:
            link_filters.append(InvitationLink.staff_id == staff_id)
        if bot_id is not None:
            link_filters.append(InvitationLink.bot_id == bot_id)
        if group_id is not None:
            link_filters.append(InvitationLink.group_id == group_id)

        stmt = (
            select(InvitationLink, TelegramBot, TelegramGroup)
            .join(TelegramBot, TelegramBot.id == InvitationLink.bot_id)
            .join(TelegramGroup, TelegramGroup.id == InvitationLink.group_id)
            .order_by(InvitationLink.id.asc())
        )
        if link_filters:
            stmt = stmt.where(*link_filters)
        links = (await self._session.execute(stmt)).all()
        if not links:
            return []

        link_ids = [r[0].id for r in links]
        visit_filters = [InvitationVisit.invite_link_id.in_(link_ids)]
        attr_filters = [InvitationAttribution.source_invite_id.in_(link_ids)]
        if start_dt is not None:
            visit_filters.append(InvitationVisit.visited_at >= start_dt)
            attr_filters.append(InvitationAttribution.attributed_at >= start_dt)
        if end_dt is not None:
            visit_filters.append(InvitationVisit.visited_at < end_dt)
            attr_filters.append(InvitationAttribution.attributed_at < end_dt)

        visit_map = dict(
            (
                await self._session.execute(
                    select(InvitationVisit.invite_link_id, func.count(InvitationVisit.id))
                    .where(*visit_filters)
                    .group_by(InvitationVisit.invite_link_id)
                )
            ).all()
        )
        attr_map = dict(
            (
                await self._session.execute(
                    select(
                        InvitationAttribution.source_invite_id,
                        func.count(InvitationAttribution.id),
                    )
                    .where(*attr_filters)
                    .group_by(InvitationAttribution.source_invite_id)
                )
            ).all()
        )
        return [
            (
                r[0],
                r[1],
                r[2],
                int(visit_map.get(r[0].id, 0)),
                int(attr_map.get(r[0].id, 0)),
            )
            for r in links
        ]
