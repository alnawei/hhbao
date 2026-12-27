"""Integration tests exercising real PostgreSQL 16, Redis 7, FastAPI probes, and DB constraints."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    BotAssignment,
    GiftRound,
    GroupBotConfig,
    InvitationAttribution,
    InvitationLink,
    PointAccount,
    PointTransaction,
    RedPacket,
    RedPacketClaim,
    StaffMember,
    SystemSetting,
    TelegramBot,
    TelegramGroup,
    User,
)


async def test_health_and_readiness_endpoints(api_client: AsyncClient) -> None:
    health_resp = await api_client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["status"] == "ok"

    ready_resp = await api_client.get("/ready")
    assert ready_resp.status_code == 200
    body = ready_resp.json()
    assert body["status"] == "ok"
    assert body["checks"]["database"]["status"] == "ok"
    assert body["checks"]["database"]["timezone"].upper() == "UTC"
    assert body["checks"]["redis"]["status"] == "ok"


async def test_redis_read_write_roundtrip(redis_client: Redis) -> None:
    key = "hhbao:phase1:health_test"
    await redis_client.set(key, "ok", ex=30)
    assert await redis_client.get(key) == "ok"
    await redis_client.delete(key)


async def test_database_timezone_and_seeded_setting(db_session: AsyncSession) -> None:
    tz = (await db_session.execute(text("SHOW TIME ZONE"))).scalar_one()
    assert tz.upper() == "UTC"

    setting = (
        await db_session.execute(
            select(SystemSetting).where(SystemSetting.setting_key == "max_assistants_per_bot")
        )
    ).scalar_one()
    assert setting.setting_value == {"value": 5}


async def test_point_account_forbids_negative_balance(db_session: AsyncSession) -> None:
    user = User(telegram_user_id=900001, first_name="Alice")
    db_session.add(user)
    await db_session.flush()

    account = PointAccount(user_id=user.id, available_balance=Decimal("-0.01"))
    db_session.add(account)
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_point_transaction_admin_deduct_checks(db_session: AsyncSession) -> None:
    admin = User(telegram_user_id=900010, first_name="Admin")
    user = User(telegram_user_id=900011, first_name="Bob")
    db_session.add_all([admin, user])
    await db_session.flush()

    # Valid negative ADMIN_DEDUCT
    valid_tx = PointTransaction(
        transaction_no="TX-DEDUCT-OK",
        idempotency_key="idem-deduct-ok",
        user_id=user.id,
        operator_id=admin.id,
        transaction_type="ADMIN_DEDUCT",
        amount=Decimal("-5.25"),
        available_before=Decimal("10.00"),
        available_after=Decimal("4.75"),
        frozen_before=Decimal("2.00"),
        frozen_after=Decimal("2.00"),
        reason="Manual adjustment test",
    )
    db_session.add(valid_tx)
    await db_session.flush()

    # Reject positive amount on ADMIN_DEDUCT
    async with db_session.begin_nested():
        db_session.add(
            PointTransaction(
                transaction_no="TX-DEDUCT-POS",
                idempotency_key="idem-deduct-pos",
                user_id=user.id,
                operator_id=admin.id,
                transaction_type="ADMIN_DEDUCT",
                amount=Decimal("5.00"),
                available_before=Decimal("4.75"),
                available_after=Decimal("9.75"),
                frozen_before=Decimal("2.00"),
                frozen_after=Decimal("2.00"),
                reason="Invalid positive",
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Reject blank reason on ADMIN_DEDUCT
    async with db_session.begin_nested():
        db_session.add(
            PointTransaction(
                transaction_no="TX-DEDUCT-NOREASON",
                idempotency_key="idem-deduct-noreason",
                user_id=user.id,
                operator_id=admin.id,
                transaction_type="ADMIN_DEDUCT",
                amount=Decimal("-1.00"),
                available_before=Decimal("4.75"),
                available_after=Decimal("3.75"),
                frozen_before=Decimal("2.00"),
                frozen_after=Decimal("2.00"),
                reason="   ",
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Reject frozen balance modification on ADMIN_DEDUCT
    async with db_session.begin_nested():
        db_session.add(
            PointTransaction(
                transaction_no="TX-DEDUCT-FROZEN",
                idempotency_key="idem-deduct-frozen",
                user_id=user.id,
                operator_id=admin.id,
                transaction_type="ADMIN_DEDUCT",
                amount=Decimal("-1.00"),
                available_before=Decimal("4.75"),
                available_after=Decimal("4.75"),
                frozen_before=Decimal("2.00"),
                frozen_after=Decimal("1.00"),
                reason="Forbidden frozen deduct",
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()


async def test_bot_and_group_partial_unique_constraints(db_session: AsyncSession) -> None:
    mgmt_1 = TelegramBot(
        telegram_bot_id=800001,
        bot_name="Mgmt 1",
        bot_username="mgmt1_bot",
        bot_type="MANAGEMENT",
        encrypted_token="enc-1",
    )
    db_session.add(mgmt_1)
    await db_session.flush()

    async with db_session.begin_nested():
        db_session.add(
            TelegramBot(
                telegram_bot_id=800002,
                bot_name="Mgmt 2",
                bot_username="mgmt2_bot",
                bot_type="MANAGEMENT",
                encrypted_token="enc-2",
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Multiple active GROUP_INTERACTION bots are allowed
    grp_bot_1 = TelegramBot(
        telegram_bot_id=800010,
        bot_name="GrpBot 1",
        bot_username="grp1_bot",
        bot_type="GROUP_INTERACTION",
        encrypted_token="enc-g1",
    )
    grp_bot_2 = TelegramBot(
        telegram_bot_id=800011,
        bot_name="GrpBot 2",
        bot_username="grp2_bot",
        bot_type="GROUP_INTERACTION",
        encrypted_token="enc-g2",
    )
    db_session.add_all([grp_bot_1, grp_bot_2])
    await db_session.flush()

    # Inactive group bound to grp_bot_1 does NOT block active group binding
    inactive_group = TelegramGroup(
        telegram_chat_id=-1001001,
        group_name="Old Group",
        interaction_bot_id=grp_bot_1.id,
        status="INACTIVE",
    )
    active_group = TelegramGroup(
        telegram_chat_id=-1001002,
        group_name="Active Group",
        interaction_bot_id=grp_bot_1.id,
        status="ACTIVE",
    )
    db_session.add_all([inactive_group, active_group])
    await db_session.flush()

    # Second ACTIVE group bound to same grp_bot_1 must fail
    async with db_session.begin_nested():
        db_session.add(
            TelegramGroup(
                telegram_chat_id=-1001003,
                group_name="Duplicate Group",
                interaction_bot_id=grp_bot_1.id,
                status="ACTIVE",
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Out-of-range expiry in group_bot_configs must fail
    async with db_session.begin_nested():
        db_session.add(GroupBotConfig(group_id=active_group.id, default_expire_minutes=1441))
        with pytest.raises(IntegrityError):
            await db_session.flush()

    async with db_session.begin_nested():
        db_session.add(GroupBotConfig(group_id=active_group.id, default_expire_minutes=0))
        with pytest.raises(IntegrityError):
            await db_session.flush()


async def test_packet_claim_round_staff_and_invitation_constraints(
    db_session: AsyncSession,
) -> None:
    user1 = User(telegram_user_id=910001, first_name="U1")
    user2 = User(telegram_user_id=910002, first_name="U2")
    db_session.add_all([user1, user2])
    await db_session.flush()

    staff1 = StaffMember(user_id=user1.id)
    staff2 = StaffMember(user_id=user2.id)
    bot = TelegramBot(
        telegram_bot_id=810001,
        bot_name="Bot A",
        bot_username="bota_bot",
        bot_type="GROUP_INTERACTION",
        encrypted_token="enc-a",
    )
    db_session.add_all([staff1, staff2, bot])
    await db_session.flush()

    group = TelegramGroup(
        telegram_chat_id=-1002001,
        group_name="Group A",
        interaction_bot_id=bot.id,
        status="ACTIVE",
    )
    db_session.add(group)
    await db_session.flush()

    # Single active PRIMARY assignment per Bot
    db_session.add(
        BotAssignment(bot_id=bot.id, staff_id=staff1.id, assignment_role="PRIMARY", status="ACTIVE")
    )
    await db_session.flush()
    async with db_session.begin_nested():
        db_session.add(
            BotAssignment(
                bot_id=bot.id, staff_id=staff2.id, assignment_role="PRIMARY", status="ACTIVE"
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    now = datetime.now(UTC)
    pkt1 = RedPacket(
        packet_no="PKT-1",
        idempotency_key="idem-pkt-1",
        group_id=group.id,
        bot_id=bot.id,
        telegram_chat_id=group.telegram_chat_id,
        creator_user_id=user1.id,
        packet_type="NORMAL",
        funding_source_type="STAFF_FUND_ACCOUNT",
        funding_source_id=staff1.id,
        total_points=Decimal("10.00"),
        total_count=5,
        config_snapshot={"version": 1},
        expires_at=now + timedelta(minutes=10),
    )
    pkt2 = RedPacket(
        packet_no="PKT-2",
        idempotency_key="idem-pkt-2",
        group_id=group.id,
        bot_id=bot.id,
        telegram_chat_id=group.telegram_chat_id,
        creator_user_id=user1.id,
        packet_type="NORMAL",
        funding_source_type="USER_ACCOUNT",
        funding_source_id=user1.id,
        total_points=Decimal("10.00"),
        total_count=5,
        config_snapshot={"version": 1},
        expires_at=now + timedelta(minutes=10),
    )
    db_session.add_all([pkt1, pkt2])
    await db_session.flush()

    # Single claim per user per packet
    db_session.add(
        RedPacketClaim(
            packet_id=pkt1.id,
            user_id=user1.id,
            first_name_snapshot="U1",
            claim_points=Decimal("2.50"),
            claim_status="FROZEN",
            idempotency_key="idem-claim-1",
        )
    )
    await db_session.flush()
    async with db_session.begin_nested():
        db_session.add(
            RedPacketClaim(
                packet_id=pkt1.id,
                user_id=user1.id,
                first_name_snapshot="U1",
                claim_points=Decimal("1.50"),
                claim_status="FROZEN",
                idempotency_key="idem-claim-dup",
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Reject deprecated LOCKED status on gift_rounds
    async with db_session.begin_nested():
        db_session.add(
            GiftRound(
                round_no="RND-BAD-STATUS",
                packet_id=pkt1.id,
                group_id=group.id,
                staff_id=staff1.id,
                funding_source_type="STAFF_FUND_ACCOUNT",
                funding_source_id=staff1.id,
                total_amount=Decimal("10.00"),
                round_status="LOCKED",
                expires_at=now + timedelta(minutes=10),
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Valid round + prevent duplicate child round with same parent_round_id
    r1 = GiftRound(
        round_no="RND-1",
        packet_id=pkt1.id,
        group_id=group.id,
        staff_id=staff1.id,
        funding_source_type="STAFF_FUND_ACCOUNT",
        funding_source_id=staff1.id,
        total_amount=Decimal("10.00"),
        round_status="BEST_LOCKED",
        next_round_status="OFFERED",
        expires_at=now + timedelta(minutes=10),
    )
    db_session.add(r1)
    await db_session.flush()

    r2 = GiftRound(
        round_no="RND-2",
        packet_id=pkt2.id,
        group_id=group.id,
        staff_id=staff1.id,
        funding_source_type="USER_ACCOUNT",
        funding_source_id=user1.id,
        total_amount=Decimal("10.00"),
        round_status="ACTIVE",
        parent_round_id=r1.id,
        expires_at=now + timedelta(minutes=10),
    )
    db_session.add(r2)
    await db_session.flush()

    pkt3 = RedPacket(
        packet_no="PKT-3",
        idempotency_key="idem-pkt-3",
        group_id=group.id,
        bot_id=bot.id,
        telegram_chat_id=group.telegram_chat_id,
        creator_user_id=user1.id,
        packet_type="NORMAL",
        funding_source_type="USER_ACCOUNT",
        funding_source_id=user1.id,
        total_points=Decimal("10.00"),
        total_count=5,
        config_snapshot={"version": 1},
        expires_at=now + timedelta(minutes=10),
    )
    db_session.add(pkt3)
    await db_session.flush()

    async with db_session.begin_nested():
        db_session.add(
            GiftRound(
                round_no="RND-DUP-CHILD",
                packet_id=pkt3.id,
                group_id=group.id,
                staff_id=staff1.id,
                funding_source_type="USER_ACCOUNT",
                funding_source_id=user1.id,
                total_amount=Decimal("10.00"),
                round_status="ACTIVE",
                parent_round_id=r1.id,
                expires_at=now + timedelta(minutes=10),
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()

    # Permanent single invitation attribution per user
    inv_link = InvitationLink(
        staff_id=staff1.id,
        bot_id=bot.id,
        group_id=group.id,
        invite_code="inv_code_1",
    )
    db_session.add(inv_link)
    await db_session.flush()

    db_session.add(
        InvitationAttribution(
            user_id=user2.id,
            staff_id=staff1.id,
            bot_id=bot.id,
            group_id=group.id,
            source_invite_id=inv_link.id,
        )
    )
    await db_session.flush()
    async with db_session.begin_nested():
        db_session.add(
            InvitationAttribution(
                user_id=user2.id,
                staff_id=staff2.id,
                bot_id=bot.id,
                group_id=group.id,
                source_invite_id=inv_link.id,
            )
        )
        with pytest.raises(IntegrityError):
            await db_session.flush()
