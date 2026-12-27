"""Real multi-connection PostgreSQL concurrency tests for red packet claiming."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.database import create_session_factory
from app.core.exceptions import ConflictError
from app.models import (
    AdminAuditLog,
    GroupBotConfig,
    PointAccount,
    PointTransaction,
    RedPacket,
    RedPacketClaim,
    ScheduledTask,
    TelegramBot,
    TelegramGroup,
    User,
    UserActivityLog,
)
from app.models.enums import BotType, PacketStatus, PacketType
from app.services.claim_service import ClaimService


async def test_concurrent_packet_claims_exact_shares_and_single_claim_per_user(
    db_engine: AsyncEngine,
) -> None:
    session_factory = create_session_factory(db_engine)
    user_ids: list[int] = []
    bot_id: int | None = None
    group_id: int | None = None
    packet_ids: list[int] = []

    try:
        async with session_factory() as s:
            creator = User(telegram_user_id=950000, first_name="Creator")
            claimers = [
                User(telegram_user_id=950001 + i, first_name=f"User{i}") for i in range(15)
            ]
            s.add_all([creator, *claimers])
            await s.flush()
            user_ids = [creator.id, *[u.id for u in claimers]]
            s.add_all([PointAccount(user_id=uid) for uid in user_ids])

            bot = TelegramBot(
                telegram_bot_id=951001,
                bot_name="ConcPktBot",
                bot_username="conc_pkt_bot",
                bot_type=BotType.GROUP_INTERACTION.value,
                encrypted_token="enc",
            )
            s.add(bot)
            await s.flush()
            bot_id = bot.id

            grp = TelegramGroup(
                telegram_chat_id=-100951001,
                group_name="ConcPktGroup",
                interaction_bot_id=bot.id,
            )
            s.add(grp)
            await s.flush()
            group_id = grp.id
            s.add(GroupBotConfig(group_id=grp.id))

            now = datetime.now(UTC)
            pkt1 = RedPacket(
                packet_no="PKT-CONC-15",
                idempotency_key="pkt-conc-15",
                group_id=grp.id,
                bot_id=bot.id,
                telegram_chat_id=grp.telegram_chat_id,
                creator_user_id=creator.id,
                packet_type=PacketType.NORMAL.value,
                funding_source_type="USER_ACCOUNT",
                funding_source_id=creator.id,
                total_points=Decimal("10.00"),
                total_count=5,
                status=PacketStatus.ACTIVE.value,
                config_snapshot={"participation_balance_threshold": "0.00", "expire_minutes": 10},
                expires_at=now + timedelta(minutes=10),
            )
            pkt2 = RedPacket(
                packet_no="PKT-CONC-1U",
                idempotency_key="pkt-conc-1u",
                group_id=grp.id,
                bot_id=bot.id,
                telegram_chat_id=grp.telegram_chat_id,
                creator_user_id=creator.id,
                packet_type=PacketType.NORMAL.value,
                funding_source_type="USER_ACCOUNT",
                funding_source_id=creator.id,
                total_points=Decimal("10.00"),
                total_count=5,
                status=PacketStatus.ACTIVE.value,
                config_snapshot={"participation_balance_threshold": "0.00", "expire_minutes": 10},
                expires_at=now + timedelta(minutes=10),
            )
            s.add_all([pkt1, pkt2])
            await s.commit()
            pkt1_id, pkt2_id = pkt1.id, pkt2.id
            packet_ids = [pkt1_id, pkt2_id]
            claimer_ids = [u.id for u in claimers]

        # 1. 15 distinct users racing for a 5-share 10.00-point packet -> exactly 5 win
        async def _claim_distinct(uid: int) -> Decimal | str:
            async with session_factory() as s:
                try:
                    res = await ClaimService(s).claim_packet(
                        packet_id=pkt1_id,
                        claimer_user_id=uid,
                        idempotency_key=f"conc-15-{uid}",
                    )
                    return res.claim_points
                except ConflictError:
                    return "CONFLICT"

        results_1 = await asyncio.gather(
            *[_claim_distinct(uid) for uid in claimer_ids],
            return_exceptions=True,
        )
        wins = [r for r in results_1 if isinstance(r, Decimal)]
        conflicts = [r for r in results_1 if r == "CONFLICT"]
        assert len(wins) == 5, f"Unexpected results: {results_1}"
        assert len(conflicts) == 10
        assert all(w >= Decimal("0.01") for w in wins)
        assert sum(wins) == Decimal("10.00")

        async with session_factory() as s:
            pkt = await s.get(RedPacket, pkt1_id)
            assert pkt is not None
            assert pkt.claimed_count == 5
            assert pkt.claimed_points == Decimal("10.00")
            assert pkt.status == PacketStatus.COMPLETED.value
            total_gain = (
                await s.execute(
                    select(func.sum(PointAccount.available_balance)).where(
                        PointAccount.user_id.in_(claimer_ids)
                    )
                )
            ).scalar_one()
            assert Decimal(total_gain) == Decimal("10.00")

        # 2. Single user firing 10 concurrent claims (distinct idempotency keys) -> exactly 1 succeeds
        single_user_id = claimer_ids[0]

        async def _claim_same_user(idx: int) -> str:
            async with session_factory() as s:
                try:
                    await ClaimService(s).claim_packet(
                        packet_id=pkt2_id,
                        claimer_user_id=single_user_id,
                        idempotency_key=f"conc-same-user-{idx}",
                    )
                    return "OK"
                except ConflictError:
                    return "CONFLICT"

        results_2 = await asyncio.gather(
            *[_claim_same_user(i) for i in range(10)],
            return_exceptions=True,
        )
        assert results_2.count("OK") == 1, f"Unexpected results: {results_2}"
        assert results_2.count("CONFLICT") == 9

        async with session_factory() as s:
            cnt = int(
                (
                    await s.execute(
                        select(func.count(RedPacketClaim.id)).where(
                            RedPacketClaim.packet_id == pkt2_id,
                            RedPacketClaim.user_id == single_user_id,
                        )
                    )
                ).scalar_one()
            )
            assert cnt == 1
    finally:
        async with session_factory() as cleanup:
            if user_ids:
                await cleanup.execute(
                    UserActivityLog.__table__.delete().where(
                        UserActivityLog.user_id.in_(user_ids)
                    )
                )
            if packet_ids:
                await cleanup.execute(
                    RedPacketClaim.__table__.delete().where(
                        RedPacketClaim.packet_id.in_(packet_ids)
                    )
                )
                await cleanup.execute(
                    ScheduledTask.__table__.delete().where(
                        ScheduledTask.reference_id.in_(packet_ids)
                    )
                )
            if user_ids:
                await cleanup.execute(
                    AdminAuditLog.__table__.delete().where(
                        AdminAuditLog.operator_id.in_(user_ids)
                    )
                )
            if packet_ids:
                await cleanup.execute(
                    RedPacket.__table__.delete().where(RedPacket.id.in_(packet_ids))
                )
            if user_ids:
                await cleanup.execute(
                    PointTransaction.__table__.delete().where(
                        PointTransaction.user_id.in_(user_ids)
                    )
                )
            if group_id is not None:
                await cleanup.execute(
                    GroupBotConfig.__table__.delete().where(GroupBotConfig.group_id == group_id)
                )
                await cleanup.execute(
                    TelegramGroup.__table__.delete().where(TelegramGroup.id == group_id)
                )
            if bot_id is not None:
                await cleanup.execute(
                    TelegramBot.__table__.delete().where(TelegramBot.id == bot_id)
                )
            if user_ids:
                await cleanup.execute(
                    PointAccount.__table__.delete().where(PointAccount.user_id.in_(user_ids))
                )
                await cleanup.execute(User.__table__.delete().where(User.id.in_(user_ids)))
            await cleanup.commit()
