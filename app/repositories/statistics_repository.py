"""Repository for Phase 7 operational statistics and ledger consistency reconciliation."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bot import TelegramBot, TelegramGroup
from app.models.enums import (
    ActivityType,
    BotRuntimeStatus,
    BotStatus,
    BotType,
    ClaimStatus,
    FundingSourceType,
    GroupStatus,
    NextRoundStatus,
    PacketStatus,
    PacketType,
    PointTransactionType,
    RewardReviewStatus,
    RoundStatus,
    StaffFundRecordType,
    StaffStatus,
    UserStatus,
)
from app.models.invitation import InvitationAttribution, InvitationVisit
from app.models.packet import RedPacket, RedPacketClaim
from app.models.point import PointAccount, PointTransaction
from app.models.round import GiftRound
from app.models.staff import StaffFundAccount, StaffFundRecord, StaffMember, StaffRewardReview
from app.models.user import User, UserActivityLog
from app.schemas.admin import (
    GroupStatisticsItem,
    GroupStatsOverview,
    LedgerReconciliationResponse,
    PacketStatsSummary,
    ReconciliationIssue,
    RoundStatsSummary,
    StaffStatsOverview,
    UserStatsSummary,
    WelfareStatisticsResponse,
)
from app.utils.decimal_utils import TWO_PLACES, ZERO, format_points


def _dec(value: object) -> Decimal:
    if value is None:
        return ZERO
    return Decimal(str(value)).quantize(TWO_PLACES)


class StatisticsRepository:
    """Read-only SQL aggregations and full ledger reconciliation checks."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_user_stats(
        self,
        *,
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        group_id: int | None = None,
    ) -> UserStatsSummary:
        status_rows = (
            await self._session.execute(select(User.status, func.count(User.id)).group_by(User.status))
        ).all()
        status_counts = {str(r[0]): int(r[1]) for r in status_rows}
        active_status = status_counts.get(UserStatus.ACTIVE.value, 0)
        frozen_users = status_counts.get(UserStatus.FROZEN.value, 0)
        disabled_users = status_counts.get(UserStatus.DISABLED.value, 0)
        total_users = active_status + frozen_users + disabled_users

        new_filters = []
        if start_dt is not None:
            new_filters.append(User.created_at >= start_dt)
        if end_dt is not None:
            new_filters.append(User.created_at < end_dt)
        new_stmt = select(func.count(User.id))
        if new_filters:
            new_stmt = new_stmt.where(*new_filters)
        new_users = int((await self._session.execute(new_stmt)).scalar_one())

        inter_filters = [UserActivityLog.activity_type == ActivityType.INTERACTION_ACTIVE.value]
        svc_filters = [UserActivityLog.activity_type == ActivityType.SERVICE_ACTIVE.value]
        if start_dt is not None:
            inter_filters.append(UserActivityLog.created_at >= start_dt)
            svc_filters.append(UserActivityLog.created_at >= start_dt)
        if end_dt is not None:
            inter_filters.append(UserActivityLog.created_at < end_dt)
            svc_filters.append(UserActivityLog.created_at < end_dt)
        if group_id is not None:
            inter_filters.append(UserActivityLog.group_id == group_id)

        inter_active = int(
            (
                await self._session.execute(
                    select(func.count(func.distinct(UserActivityLog.user_id))).where(*inter_filters)
                )
            ).scalar_one()
        )
        svc_stmt = select(func.count(func.distinct(UserActivityLog.user_id)))
        if group_id is not None:
            svc_stmt = svc_stmt.join(
                InvitationAttribution,
                InvitationAttribution.user_id == UserActivityLog.user_id,
            ).where(InvitationAttribution.group_id == group_id, *svc_filters)
        else:
            svc_stmt = svc_stmt.where(*svc_filters)
        svc_active = int((await self._session.execute(svc_stmt)).scalar_one())

        bal_row = (
            await self._session.execute(
                select(
                    func.coalesce(func.sum(PointAccount.available_balance), ZERO),
                    func.coalesce(func.sum(PointAccount.frozen_balance), ZERO),
                )
            )
        ).one()
        total_avail = _dec(bal_row[0])
        total_frozen = _dec(bal_row[1])
        return UserStatsSummary(
            total_users=total_users,
            new_users=new_users,
            active_status_users=active_status,
            frozen_users=frozen_users,
            disabled_users=disabled_users,
            interaction_active_users=inter_active,
            service_active_users=svc_active,
            total_available_points=total_avail,
            total_frozen_points=total_frozen,
            total_user_points=(total_avail + total_frozen).quantize(TWO_PLACES),
        )

    async def get_packet_stats(
        self,
        *,
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        group_id: int | None = None,
    ) -> PacketStatsSummary:
        pkt_filters = []
        claim_filters = []
        if start_dt is not None:
            pkt_filters.append(RedPacket.created_at >= start_dt)
            claim_filters.append(RedPacketClaim.claimed_at >= start_dt)
        if end_dt is not None:
            pkt_filters.append(RedPacket.created_at < end_dt)
            claim_filters.append(RedPacketClaim.claimed_at < end_dt)
        if group_id is not None:
            pkt_filters.append(RedPacket.group_id == group_id)
            claim_filters.append(RedPacket.group_id == group_id)

        pkt_rows = (
            await self._session.execute(
                select(
                    RedPacket.packet_type,
                    RedPacket.status,
                    RedPacket.scheduled_at,
                    RedPacket.total_points,
                ).where(*pkt_filters)
            )
        ).all()

        total_packets = len(pkt_rows)
        normal_packets = 0
        welfare_packets = 0
        scheduled_packets = 0
        published_success = 0
        publish_failed = 0
        cancelled = 0
        total_created_points = ZERO
        published_statuses = {
            PacketStatus.ACTIVE.value,
            PacketStatus.SETTLING.value,
            PacketStatus.COMPLETED.value,
            PacketStatus.EXPIRED.value,
            PacketStatus.REFUNDED.value,
        }
        for ptype, pstatus, sched_at, total_pts in pkt_rows:
            if ptype == PacketType.WELFARE.value:
                welfare_packets += 1
            else:
                normal_packets += 1
            if sched_at is not None or pstatus == PacketStatus.SCHEDULED.value:
                scheduled_packets += 1
            if pstatus == PacketStatus.PUBLISH_FAILED.value:
                publish_failed += 1
            elif pstatus == PacketStatus.CANCELLED.value:
                cancelled += 1
            elif pstatus in published_statuses:
                published_success += 1
            total_created_points = (total_created_points + _dec(total_pts)).quantize(TWO_PLACES)

        claim_stmt = (
            select(
                RedPacketClaim.claim_status,
                func.count(RedPacketClaim.id),
                func.coalesce(func.sum(RedPacketClaim.claim_points), ZERO),
            )
            .join(RedPacket, RedPacket.id == RedPacketClaim.packet_id)
            .where(*claim_filters)
            .group_by(RedPacketClaim.claim_status)
        )
        claim_rows = (await self._session.execute(claim_stmt)).all()
        claims_count = 0
        released_pts = ZERO
        frozen_pts = ZERO
        refunded_pts = ZERO
        for cstatus, cnt, pts in claim_rows:
            claims_count += int(cnt)
            if cstatus == ClaimStatus.RELEASED.value:
                released_pts = _dec(pts)
            elif cstatus == ClaimStatus.FROZEN.value:
                frozen_pts = _dec(pts)
            elif cstatus == ClaimStatus.REFUNDED.value:
                refunded_pts = _dec(pts)

        participants_stmt = (
            select(func.count(func.distinct(RedPacketClaim.user_id)))
            .join(RedPacket, RedPacket.id == RedPacketClaim.packet_id)
            .where(*claim_filters)
        )
        participants_count = int((await self._session.execute(participants_stmt)).scalar_one())

        # Ledger-aligned distributed and refunded totals from append-only point_transactions & staff_fund_records
        tx_dist_filters = [
            PointTransaction.transaction_type.in_(
                (
                    PointTransactionType.PACKET_CLAIM_DIRECT.value,
                    PointTransactionType.CLAIM_RELEASE.value,
                )
            )
        ]
        tx_refund_filters = [
            PointTransaction.transaction_type.in_(
                (
                    PointTransactionType.PACKET_REFUND.value,
                    PointTransactionType.SCHEDULED_PACKET_CANCEL_REFUND.value,
                    PointTransactionType.CLAIM_REFUND.value,
                )
            )
        ]
        sfr_refund_filters = [
            StaffFundRecord.record_type.in_(
                (
                    StaffFundRecordType.PACKET_REFUND.value,
                    StaffFundRecordType.SCHEDULED_PACKET_CANCEL_REFUND.value,
                    StaffFundRecordType.ROUND_UNCLAIMED_RETURN.value,
                )
            )
        ]
        if start_dt is not None:
            tx_dist_filters.append(PointTransaction.created_at >= start_dt)
            tx_refund_filters.append(PointTransaction.created_at >= start_dt)
            sfr_refund_filters.append(StaffFundRecord.created_at >= start_dt)
        if end_dt is not None:
            tx_dist_filters.append(PointTransaction.created_at < end_dt)
            tx_refund_filters.append(PointTransaction.created_at < end_dt)
            sfr_refund_filters.append(StaffFundRecord.created_at < end_dt)

        if group_id is not None:
            grp_pkt_subq = select(RedPacket.id).where(RedPacket.group_id == group_id)
            grp_rnd_subq = select(GiftRound.id).where(GiftRound.group_id == group_id)
            ref_filter_pt = or_(
                and_(
                    PointTransaction.reference_type == "RED_PACKET",
                    PointTransaction.reference_id.in_(grp_pkt_subq),
                ),
                and_(
                    PointTransaction.reference_type == "GIFT_ROUND",
                    PointTransaction.reference_id.in_(grp_rnd_subq),
                ),
            )
            ref_filter_sfr = or_(
                and_(
                    StaffFundRecord.reference_type == "RED_PACKET",
                    StaffFundRecord.reference_id.in_(grp_pkt_subq),
                ),
                and_(
                    StaffFundRecord.reference_type == "GIFT_ROUND",
                    StaffFundRecord.reference_id.in_(grp_rnd_subq),
                ),
            )
            tx_dist_filters.append(ref_filter_pt)
            tx_refund_filters.append(ref_filter_pt)
            sfr_refund_filters.append(ref_filter_sfr)

        ledger_distributed = _dec(
            (
                await self._session.execute(
                    select(func.coalesce(func.sum(PointTransaction.amount), ZERO)).where(
                        *tx_dist_filters
                    )
                )
            ).scalar_one()
        )
        user_refunds = _dec(
            (
                await self._session.execute(
                    select(func.coalesce(func.sum(PointTransaction.amount), ZERO)).where(
                        *tx_refund_filters
                    )
                )
            ).scalar_one()
        )
        staff_refunds = _dec(
            (
                await self._session.execute(
                    select(func.coalesce(func.sum(StaffFundRecord.amount), ZERO)).where(
                        *sfr_refund_filters
                    )
                )
            ).scalar_one()
        )

        return PacketStatsSummary(
            total_packets=total_packets,
            normal_packets=normal_packets,
            welfare_packets=welfare_packets,
            scheduled_packets=scheduled_packets,
            published_success_packets=published_success,
            publish_failed_packets=publish_failed,
            cancelled_packets=cancelled,
            claims_count=claims_count,
            claim_participants_count=participants_count,
            total_created_points=total_created_points,
            total_released_claim_points=released_pts,
            total_frozen_claim_points=frozen_pts,
            total_refunded_claim_points=refunded_pts,
            ledger_distributed_points=ledger_distributed,
            ledger_refunded_points=(user_refunds + staff_refunds).quantize(TWO_PLACES),
        )

    async def get_round_stats(
        self,
        *,
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        group_id: int | None = None,
    ) -> RoundStatsSummary:
        filters = []
        if start_dt is not None:
            filters.append(GiftRound.created_at >= start_dt)
        if end_dt is not None:
            filters.append(GiftRound.created_at < end_dt)
        if group_id is not None:
            filters.append(GiftRound.group_id == group_id)

        rows = (
            await self._session.execute(
                select(GiftRound.round_status, GiftRound.next_round_status).where(*filters)
            )
        ).all()
        stranded_states = {
            RoundStatus.BEST_LOCKED.value,
            RoundStatus.EXPIRED.value,
            RoundStatus.ROLLBACK.value,
        }
        return RoundStatsSummary(
            total_rounds=len(rows),
            active_rounds=sum(1 for r, _ in rows if r == RoundStatus.ACTIVE.value),
            completed_rounds=sum(1 for r, _ in rows if r == RoundStatus.COMPLETED.value),
            refunded_rounds=sum(1 for r, _ in rows if r == RoundStatus.REFUNDED.value),
            stranded_rounds=sum(1 for r, _ in rows if r in stranded_states),
            next_rounds_created=sum(1 for _, n in rows if n == NextRoundStatus.CREATED.value),
            next_rounds_declined=sum(1 for _, n in rows if n == NextRoundStatus.DECLINED.value),
            next_rounds_failed=sum(1 for _, n in rows if n == NextRoundStatus.FAILED.value),
        )

    async def get_group_overview_and_breakdown(
        self,
        *,
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        group_id: int | None = None,
    ) -> tuple[GroupStatsOverview, list[GroupStatisticsItem]]:
        bots = list((await self._session.execute(select(TelegramBot))).scalars().all())
        bot_map = {b.id: b for b in bots}
        all_groups = list(
            (await self._session.execute(select(TelegramGroup).order_by(TelegramGroup.id.asc())))
            .scalars()
            .all()
        )
        overview = GroupStatsOverview(
            total_groups=len(all_groups),
            active_groups=sum(1 for g in all_groups if g.status == GroupStatus.ACTIVE.value),
            total_bots=len(bots),
            active_bots=sum(1 for b in bots if b.status == BotStatus.ACTIVE.value),
            interaction_bots=sum(
                1 for b in bots if b.bot_type == BotType.GROUP_INTERACTION.value
            ),
            error_bots=sum(
                1
                for b in bots
                if b.status == BotStatus.ACTIVE.value
                and b.runtime_status == BotRuntimeStatus.ERROR.value
            ),
        )

        target_groups = [g for g in all_groups if group_id is None or g.id == group_id]
        breakdown: list[GroupStatisticsItem] = []
        for grp in target_groups:
            pkt_filters = [RedPacket.group_id == grp.id]
            claim_filters = [RedPacket.group_id == grp.id]
            act_filters = [
                UserActivityLog.group_id == grp.id,
                UserActivityLog.activity_type == ActivityType.INTERACTION_ACTIVE.value,
            ]
            if start_dt is not None:
                pkt_filters.append(RedPacket.created_at >= start_dt)
                claim_filters.append(RedPacketClaim.claimed_at >= start_dt)
                act_filters.append(UserActivityLog.created_at >= start_dt)
            if end_dt is not None:
                pkt_filters.append(RedPacket.created_at < end_dt)
                claim_filters.append(RedPacketClaim.claimed_at < end_dt)
                act_filters.append(UserActivityLog.created_at < end_dt)

            p_row = (
                await self._session.execute(
                    select(
                        func.count(RedPacket.id),
                        func.coalesce(func.sum(RedPacket.total_points), ZERO),
                    ).where(*pkt_filters)
                )
            ).one()
            w_cnt = int(
                (
                    await self._session.execute(
                        select(func.count(RedPacket.id)).where(
                            *pkt_filters, RedPacket.packet_type == PacketType.WELFARE.value
                        )
                    )
                ).scalar_one()
            )
            c_row = (
                await self._session.execute(
                    select(
                        func.count(RedPacketClaim.id),
                        func.count(func.distinct(RedPacketClaim.user_id)),
                        func.coalesce(func.sum(RedPacketClaim.claim_points), ZERO),
                    )
                    .join(RedPacket, RedPacket.id == RedPacketClaim.packet_id)
                    .where(*claim_filters)
                )
            ).one()
            inter_cnt = int(
                (
                    await self._session.execute(
                        select(func.count(func.distinct(UserActivityLog.user_id))).where(
                            *act_filters
                        )
                    )
                ).scalar_one()
            )
            bound_bot = (
                bot_map.get(grp.interaction_bot_id)
                if grp.interaction_bot_id is not None
                else None
            )
            breakdown.append(
                GroupStatisticsItem(
                    group_id=grp.id,
                    group_name=grp.group_name,
                    status=grp.status,
                    interaction_bot_id=grp.interaction_bot_id,
                    interaction_bot_username=(
                        bound_bot.bot_username if bound_bot is not None else None
                    ),
                    packets_count=int(p_row[0]),
                    welfare_packets_count=w_cnt,
                    claims_count=int(c_row[0]),
                    packet_participants_count=int(c_row[1]),
                    interaction_active_users=inter_cnt,
                    total_packet_points=_dec(p_row[1]),
                    total_claimed_points=_dec(c_row[2]),
                )
            )
        return overview, breakdown

    async def get_staff_overview(
        self,
        *,
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        group_id: int | None = None,
    ) -> StaffStatsOverview:
        staff_rows = (
            await self._session.execute(
                select(StaffMember.staff_status, func.count(StaffMember.id)).group_by(
                    StaffMember.staff_status
                )
            )
        ).all()
        staff_counts = {str(r[0]): int(r[1]) for r in staff_rows}
        active_staff = staff_counts.get(StaffStatus.ACTIVE.value, 0)
        total_staff = sum(staff_counts.values())

        fund_row = (
            await self._session.execute(
                select(
                    func.coalesce(func.sum(StaffFundAccount.available_balance), ZERO),
                    func.coalesce(func.sum(StaffFundAccount.frozen_balance), ZERO),
                )
            )
        ).one()

        visit_filters = []
        attr_filters = []
        if start_dt is not None:
            visit_filters.append(InvitationVisit.visited_at >= start_dt)
            attr_filters.append(InvitationAttribution.attributed_at >= start_dt)
        if end_dt is not None:
            visit_filters.append(InvitationVisit.visited_at < end_dt)
            attr_filters.append(InvitationAttribution.attributed_at < end_dt)
        if group_id is not None:
            visit_filters.append(InvitationVisit.group_id == group_id)
            attr_filters.append(InvitationAttribution.group_id == group_id)

        visits_stmt = select(func.count(InvitationVisit.id))
        attrs_stmt = select(func.count(InvitationAttribution.id))
        if visit_filters:
            visits_stmt = visits_stmt.where(*visit_filters)
        if attr_filters:
            attrs_stmt = attrs_stmt.where(*attr_filters)
        total_visits = int((await self._session.execute(visits_stmt)).scalar_one())
        total_attrs = int((await self._session.execute(attrs_stmt)).scalar_one())

        rev_rows = (
            await self._session.execute(
                select(
                    StaffRewardReview.review_status, func.count(StaffRewardReview.id)
                ).group_by(StaffRewardReview.review_status)
            )
        ).all()
        rev_counts = {str(r[0]): int(r[1]) for r in rev_rows}

        return StaffStatsOverview(
            total_staff=total_staff,
            active_staff=active_staff,
            total_staff_fund_available=_dec(fund_row[0]),
            total_staff_fund_frozen=_dec(fund_row[1]),
            total_invite_visits=total_visits,
            total_attributed_users=total_attrs,
            pending_reward_reviews=rev_counts.get(RewardReviewStatus.PENDING.value, 0),
            approved_reward_reviews=rev_counts.get(RewardReviewStatus.APPROVED.value, 0),
            rejected_reward_reviews=rev_counts.get(RewardReviewStatus.REJECTED.value, 0),
        )

    async def get_welfare_stats(
        self,
        *,
        start_date_obj: object = None,
        end_date_obj: object = None,
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        group_id: int | None = None,
    ) -> WelfareStatisticsResponse:
        pkt_filters = [RedPacket.packet_type == PacketType.WELFARE.value]
        if start_dt is not None:
            pkt_filters.append(RedPacket.created_at >= start_dt)
        if end_dt is not None:
            pkt_filters.append(RedPacket.created_at < end_dt)
        if group_id is not None:
            pkt_filters.append(RedPacket.group_id == group_id)

        pkts = list(
            (await self._session.execute(select(RedPacket).where(*pkt_filters))).scalars().all()
        )
        pkt_ids = [p.id for p in pkts]
        total_points = ZERO
        claimed_points = ZERO
        for p in pkts:
            total_points = (total_points + _dec(p.total_points)).quantize(TWO_PLACES)
            claimed_points = (claimed_points + _dec(p.claimed_points)).quantize(TWO_PLACES)

        claims_count = 0
        participants_count = 0
        refunded_points = ZERO
        if pkt_ids:
            c_row = (
                await self._session.execute(
                    select(
                        func.count(RedPacketClaim.id),
                        func.count(func.distinct(RedPacketClaim.user_id)),
                    ).where(RedPacketClaim.packet_id.in_(pkt_ids))
                )
            ).one()
            claims_count = int(c_row[0])
            participants_count = int(c_row[1])
            refunded_points = _dec(
                (
                    await self._session.execute(
                        select(func.coalesce(func.sum(PointTransaction.amount), ZERO)).where(
                            PointTransaction.reference_type == "RED_PACKET",
                            PointTransaction.reference_id.in_(pkt_ids),
                            PointTransaction.transaction_type.in_(
                                (
                                    PointTransactionType.PACKET_REFUND.value,
                                    PointTransactionType.SCHEDULED_PACKET_CANCEL_REFUND.value,
                                )
                            ),
                        )
                    )
                ).scalar_one()
            )

        return WelfareStatisticsResponse(
            start_date=start_date_obj,  # type: ignore[arg-type]
            end_date=end_date_obj,  # type: ignore[arg-type]
            group_id=group_id,
            total_welfare_packets=len(pkts),
            scheduled_count=sum(1 for p in pkts if p.status == PacketStatus.SCHEDULED.value),
            active_count=sum(1 for p in pkts if p.status == PacketStatus.ACTIVE.value),
            completed_count=sum(1 for p in pkts if p.status == PacketStatus.COMPLETED.value),
            refunded_count=sum(1 for p in pkts if p.status == PacketStatus.REFUNDED.value),
            cancelled_count=sum(1 for p in pkts if p.status == PacketStatus.CANCELLED.value),
            publish_failed_count=sum(
                1 for p in pkts if p.status == PacketStatus.PUBLISH_FAILED.value
            ),
            total_points=total_points,
            claimed_points=claimed_points,
            refunded_points=refunded_points,
            claims_count=claims_count,
            participants_count=participants_count,
        )

    async def run_ledger_reconciliation(
        self, *, now: datetime
    ) -> LedgerReconciliationResponse:
        issues: list[ReconciliationIssue] = []

        # 1. User PointAccount chain & delta-sum reconciliation
        user_accounts = list(
            (await self._session.execute(select(PointAccount).order_by(PointAccount.id.asc())))
            .scalars()
            .all()
        )
        all_txs = list(
            (await self._session.execute(select(PointTransaction).order_by(PointTransaction.id.asc())))
            .scalars()
            .all()
        )
        tx_by_user: dict[int, list[PointTransaction]] = {}
        for tx in all_txs:
            tx_by_user.setdefault(tx.user_id, []).append(tx)

        mismatched_users: set[int] = set()
        for acc in user_accounts:
            avail = _dec(acc.available_balance)
            frozen = _dec(acc.frozen_balance)
            if avail < ZERO or frozen < ZERO:
                mismatched_users.add(acc.user_id)
                issues.append(
                    ReconciliationIssue(
                        category="USER_ACCOUNT_NEGATIVE",
                        target_type="point_account",
                        target_id=acc.id,
                        message=f"用户 #{acc.user_id} 存在负余额",
                        expected=">= 0.00",
                        actual=f"avail={format_points(avail)}, frozen={format_points(frozen)}",
                    )
                )
            txs = tx_by_user.get(acc.user_id, [])
            exp_avail = ZERO
            exp_frozen = ZERO
            for tx in txs:
                ab = _dec(tx.available_before)
                aa = _dec(tx.available_after)
                fb = _dec(tx.frozen_before)
                fa = _dec(tx.frozen_after)
                if ab != exp_avail or fb != exp_frozen:
                    mismatched_users.add(acc.user_id)
                    issues.append(
                        ReconciliationIssue(
                            category="USER_LEDGER_CHAIN_BREAK",
                            target_type="point_transaction",
                            target_id=tx.id,
                            message=f"用户 #{acc.user_id} 流水 #{tx.id} 前值与上笔后值不连续",
                            expected=f"avail={format_points(exp_avail)}, frozen={format_points(exp_frozen)}",
                            actual=f"avail={format_points(ab)}, frozen={format_points(fb)}",
                        )
                    )
                exp_avail = aa
                exp_frozen = fa
            if exp_avail != avail or exp_frozen != frozen:
                mismatched_users.add(acc.user_id)
                issues.append(
                    ReconciliationIssue(
                        category="USER_BALANCE_MISMATCH",
                        target_type="point_account",
                        target_id=acc.id,
                        message=f"用户 #{acc.user_id} 账户余额与流水汇总不一致",
                        expected=f"avail={format_points(exp_avail)}, frozen={format_points(exp_frozen)}",
                        actual=f"avail={format_points(avail)}, frozen={format_points(frozen)}",
                    )
                )

        # 2. StaffFundAccount chain & delta-sum reconciliation
        staff_accounts = list(
            (
                await self._session.execute(
                    select(StaffFundAccount).order_by(StaffFundAccount.id.asc())
                )
            )
            .scalars()
            .all()
        )
        all_sfrs = list(
            (await self._session.execute(select(StaffFundRecord).order_by(StaffFundRecord.id.asc())))
            .scalars()
            .all()
        )
        sfr_by_acc: dict[int, list[StaffFundRecord]] = {}
        for rec in all_sfrs:
            sfr_by_acc.setdefault(rec.fund_account_id, []).append(rec)

        mismatched_staff: set[int] = set()
        for acc in staff_accounts:
            avail = _dec(acc.available_balance)
            frozen = _dec(acc.frozen_balance)
            if avail < ZERO or frozen < ZERO:
                mismatched_staff.add(acc.id)
                issues.append(
                    ReconciliationIssue(
                        category="STAFF_ACCOUNT_NEGATIVE",
                        target_type="staff_fund_account",
                        target_id=acc.id,
                        message=f"工作人员 #{acc.staff_id} 礼包资金账户存在负余额",
                        expected=">= 0.00",
                        actual=f"avail={format_points(avail)}, frozen={format_points(frozen)}",
                    )
                )
            recs = sfr_by_acc.get(acc.id, [])
            exp_avail = ZERO
            exp_frozen = ZERO
            for rec in recs:
                ab = _dec(rec.available_before)
                aa = _dec(rec.available_after)
                fb = _dec(rec.frozen_before)
                fa = _dec(rec.frozen_after)
                if ab != exp_avail or fb != exp_frozen:
                    mismatched_staff.add(acc.id)
                    issues.append(
                        ReconciliationIssue(
                            category="STAFF_LEDGER_CHAIN_BREAK",
                            target_type="staff_fund_record",
                            target_id=rec.id,
                            message=f"工作人员 #{acc.staff_id} 资金流水 #{rec.id} 前值不连续",
                            expected=f"avail={format_points(exp_avail)}, frozen={format_points(exp_frozen)}",
                            actual=f"avail={format_points(ab)}, frozen={format_points(fb)}",
                        )
                    )
                exp_avail = aa
                exp_frozen = fa
            if exp_avail != avail or exp_frozen != frozen:
                mismatched_staff.add(acc.id)
                issues.append(
                    ReconciliationIssue(
                        category="STAFF_BALANCE_MISMATCH",
                        target_type="staff_fund_account",
                        target_id=acc.id,
                        message=f"工作人员 #{acc.staff_id} 礼包资金余额与流水汇总不一致",
                        expected=f"avail={format_points(exp_avail)}, frozen={format_points(exp_frozen)}",
                        actual=f"avail={format_points(avail)}, frozen={format_points(frozen)}",
                    )
                )

        # 3. RedPacket consistency against RedPacketClaim
        packets = list(
            (await self._session.execute(select(RedPacket).order_by(RedPacket.id.asc())))
            .scalars()
            .all()
        )
        pkt_map = {p.id: p for p in packets}
        claims = list(
            (await self._session.execute(select(RedPacketClaim).order_by(RedPacketClaim.id.asc())))
            .scalars()
            .all()
        )
        claims_by_pkt: dict[int, list[RedPacketClaim]] = {}
        claims_by_round: dict[int, list[RedPacketClaim]] = {}
        for c in claims:
            claims_by_pkt.setdefault(c.packet_id, []).append(c)
            if c.round_id is not None:
                claims_by_round.setdefault(c.round_id, []).append(c)

        mismatched_pkts: set[int] = set()
        for pkt in packets:
            pcs = claims_by_pkt.get(pkt.id, [])
            actual_cnt = len(pcs)
            actual_pts = sum((_dec(c.claim_points) for c in pcs), ZERO).quantize(TWO_PLACES)
            stored_pts = _dec(pkt.claimed_points)
            total_pts = _dec(pkt.total_points)
            if actual_cnt != pkt.claimed_count or actual_pts != stored_pts or stored_pts > total_pts:
                mismatched_pkts.add(pkt.id)
                issues.append(
                    ReconciliationIssue(
                        category="PACKET_CLAIM_MISMATCH",
                        target_type="red_packet",
                        target_id=pkt.id,
                        message=f"红包 #{pkt.id} 已领取统计与领取明细不一致",
                        expected=f"count={actual_cnt}, points={format_points(actual_pts)}",
                        actual=f"count={pkt.claimed_count}, points={format_points(stored_pts)}, total={format_points(total_pts)}",
                    )
                )
            if pkt.status in {
                PacketStatus.CANCELLED.value,
                PacketStatus.PUBLISH_FAILED.value,
            } and actual_cnt > 0:
                mismatched_pkts.add(pkt.id)
                issues.append(
                    ReconciliationIssue(
                        category="PACKET_INVALID_CLAIMS",
                        target_type="red_packet",
                        target_id=pkt.id,
                        message=f"已取消/发布失败红包 #{pkt.id} 不应存在领取记录",
                        expected="0",
                        actual=str(actual_cnt),
                    )
                )

        # 4. GiftRound consistency
        rounds = list(
            (await self._session.execute(select(GiftRound).order_by(GiftRound.id.asc())))
            .scalars()
            .all()
        )
        mismatched_rounds: set[int] = set()
        for rnd in rounds:
            pkt = pkt_map.get(rnd.packet_id)
            if pkt is not None and _dec(rnd.total_amount) != _dec(pkt.total_points):
                mismatched_rounds.add(rnd.id)
                issues.append(
                    ReconciliationIssue(
                        category="ROUND_TOTAL_MISMATCH",
                        target_type="gift_round",
                        target_id=rnd.id,
                        message=f"轮次 #{rnd.id} 总额与关联红包总额不一致",
                        expected=format_points(_dec(pkt.total_points)),
                        actual=format_points(_dec(rnd.total_amount)),
                    )
                )
            rcs = claims_by_round.get(rnd.id, [])
            if rnd.round_status in {
                RoundStatus.SUCCESS.value,
                RoundStatus.COMPLETED.value,
                RoundStatus.REFUNDED.value,
            }:
                frozen_left = sum(1 for c in rcs if c.claim_status == ClaimStatus.FROZEN.value)
                if frozen_left > 0:
                    mismatched_rounds.add(rnd.id)
                    issues.append(
                        ReconciliationIssue(
                            category="ROUND_STALE_FROZEN_CLAIMS",
                            target_type="gift_round",
                            target_id=rnd.id,
                            message=f"已结算轮次 #{rnd.id} 仍存在未解冻/未退回的 FROZEN 领取记录",
                            expected="0",
                            actual=str(frozen_left),
                        )
                    )
            if rnd.round_status == RoundStatus.REFUNDED.value:
                released_cnt = sum(1 for c in rcs if c.claim_status == ClaimStatus.RELEASED.value)
                if released_cnt > 0:
                    mismatched_rounds.add(rnd.id)
                    issues.append(
                        ReconciliationIssue(
                            category="ROUND_REFUNDED_HAS_RELEASED",
                            target_type="gift_round",
                            target_id=rnd.id,
                            message=f"已退款轮次 #{rnd.id} 不应存在 RELEASED 领取记录",
                            expected="0",
                            actual=str(released_cnt),
                        )
                    )
            if rnd.round_status in {RoundStatus.SUCCESS.value, RoundStatus.COMPLETED.value}:
                refunded_cnt = sum(1 for c in rcs if c.claim_status == ClaimStatus.REFUNDED.value)
                if refunded_cnt > 0:
                    mismatched_rounds.add(rnd.id)
                    issues.append(
                        ReconciliationIssue(
                            category="ROUND_SUCCESS_HAS_REFUNDED",
                            target_type="gift_round",
                            target_id=rnd.id,
                            message=f"成功轮次 #{rnd.id} 不应存在 REFUNDED 领取记录",
                            expected="0",
                            actual=str(refunded_cnt),
                        )
                    )
                if rnd.best_user_id is None or rnd.best_claim_id is None:
                    mismatched_rounds.add(rnd.id)
                    issues.append(
                        ReconciliationIssue(
                            category="ROUND_MISSING_BEST_WINNER",
                            target_type="gift_round",
                            target_id=rnd.id,
                            message=f"成功轮次 #{rnd.id} 缺少 best_user_id 或 best_claim_id",
                            expected="non-null",
                            actual=f"best_user_id={rnd.best_user_id}, best_claim_id={rnd.best_claim_id}",
                        )
                    )

        return LedgerReconciliationResponse(
            checked_at=now,
            is_consistent=len(issues) == 0,
            checked_user_accounts=len(user_accounts),
            mismatched_user_accounts=len(mismatched_users),
            checked_staff_accounts=len(staff_accounts),
            mismatched_staff_accounts=len(mismatched_staff),
            checked_packets=len(packets),
            mismatched_packets=len(mismatched_pkts),
            checked_rounds=len(rounds),
            mismatched_rounds=len(mismatched_rounds),
            issues=issues,
        )
