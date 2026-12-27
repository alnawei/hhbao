"""Integration tests for Phase 4: group configs, single-source perms, packets, retries, claims, and Bots."""

from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import re
from typing import Any

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteWebhook,
    EditMessageText,
    SendMessage,
    SetWebhook,
    TelegramMethod,
)
from aiogram.methods.base import TelegramType
from aiogram.types import Message
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.bots.manager import BotManager
from app.bots.telegram_client import TelegramBotIdentity
from app.config import Settings
from app.core.database import get_db_session
from app.core.exceptions import (
    AccountFrozenError,
    ConflictError,
    InsufficientBalanceError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.security import TokenCipher, generate_encryption_key
from app.main import create_app
from app.models import (
    AdminUser,
    BotAssignment,
    GroupBotConfig,
    PointAccount,
    RedPacket,
    RedPacketClaim,
    StaffFundAccount,
    StaffFundRecord,
    StaffMember,
    TelegramBot,
    TelegramGroup,
    User,
    UserActivityLog,
)
from app.models.enums import (
    ActivityType,
    AdminPermissionCode,
    AdminRole,
    AssignmentRole,
    ClaimStatus,
    FundingSourceType,
    GroupPermissionCode,
    GroupRoleName,
    PacketStatus,
    PacketType,
    PermissionEffect,
    PointTransactionType,
    ScheduledTaskStatus,
    ScheduledTaskType,
    StaffFundRecordType,
    UserStatus,
)
from app.repositories.task_repository import TaskRepository
from app.schemas.group import GroupConfigUpdateRequest
from app.services.claim_service import ClaimService
from app.services.group_service import GroupService
from app.services.packet_service import PacketService
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.staff_fund_service import StaffFundService
from app.tasks.packet_tasks import PacketTaskProcessor


class FakeVerifier:
    def __init__(self, identities: dict[str, TelegramBotIdentity]) -> None:
        self._identities = identities

    async def verify_token(self, raw_token: str) -> TelegramBotIdentity:
        if raw_token not in self._identities:
            raise ValidationError("Invalid Telegram Bot token")
        return self._identities[raw_token]


class FlakyPublisher:
    """Deterministic fake Telegram publisher simulating transient or permanent send failures."""

    def __init__(self, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.attempts = 0
        self.sent: list[dict[str, Any]] = []
        self.edited: list[dict[str, Any]] = []

    async def send_group_packet_message(
        self,
        *,
        bot_id: int,
        chat_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> int:
        self.attempts += 1
        if self.attempts <= self.fail_times:
            raise RuntimeError(f"Telegram timeout #{self.attempts}")
        msg_id = 5000 + self.attempts
        self.sent.append({"bot_id": bot_id, "chat_id": chat_id, "message_id": msg_id, "text": text})
        return msg_id

    async def edit_group_packet_message(
        self,
        *,
        bot_id: int,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> bool:
        self.edited.append(
            {"bot_id": bot_id, "chat_id": chat_id, "message_id": message_id, "text": text}
        )
        return True


class RecordingBotSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.sent_messages: list[SendMessage] = []
        self.answers: list[AnswerCallbackQuery] = []
        self.edits: list[EditMessageText] = []

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,
    ) -> Any:
        if isinstance(method, (SetWebhook, DeleteWebhook)):
            return True
        if isinstance(method, AnswerCallbackQuery):
            self.answers.append(method)
            return True
        if isinstance(method, EditMessageText):
            self.edits.append(method)
            return True
        if isinstance(method, SendMessage):
            self.sent_messages.append(method)
            return Message.model_validate(
                {
                    "message_id": len(self.sent_messages),
                    "date": 1735266000,
                    "chat": {
                        "id": method.chat_id,
                        "type": "private" if method.chat_id > 0 else "supergroup",
                    },
                    "text": method.text,
                }
            )
        return True

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        yield b""

    async def close(self) -> None:
        return None


P4_TOKENS = {
    "mgmt": "400001:AAFakeMgmt_00000000000000000000001",
    "grp1": "400011:AAFakeGrp1_00000000000000000000011",
}


@pytest_asyncio.fixture
async def phase4_env(
    settings: Settings,
    db_engine: AsyncEngine,
    redis_client: Redis,
) -> AsyncIterator[
    tuple[
        AsyncClient,
        async_sessionmaker[AsyncSession],
        BotManager,
        dict[str, RecordingBotSession],
        dict[str, str],
    ]
]:
    cipher = TokenCipher(generate_encryption_key())
    verifier = FakeVerifier(
        {
            P4_TOKENS["mgmt"]: TelegramBotIdentity(400001, "P4Mgmt", "p4_mgmt_bot"),
            P4_TOKENS["grp1"]: TelegramBotIdentity(400011, "P4Grp1", "p4_grp1_bot"),
        }
    )
    sessions_by_token: dict[str, RecordingBotSession] = {}

    def _bot_factory(token: str) -> Bot:
        rec = RecordingBotSession()
        sessions_by_token[token] = rec
        return Bot(token=token, session=rec)

    test_settings = settings.model_copy(
        update={
            "api_secret_key": "test-phase4-api-key",
            "bot_run_mode": "webhook",
            "webhook_base_url": "https://example.test",
            "bot_autostart": False,
        }
    )

    async with db_engine.connect() as conn:
        outer_tx = await conn.begin()
        session_factory = async_sessionmaker(
            bind=conn,
            class_=AsyncSession,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        bot_manager = BotManager(
            session_factory=session_factory,
            token_cipher=cipher,
            redis_client=redis_client,
            run_mode="webhook",
            webhook_base_url="https://example.test",
            bot_factory=_bot_factory,
            token_verifier=verifier,
        )
        app = create_app(test_settings)
        app.state.settings = test_settings
        app.state.db_engine = db_engine
        app.state.session_factory = session_factory
        app.state.redis_client = redis_client
        app.state.token_cipher = cipher
        app.state.token_verifier = verifier
        app.state.bot_manager = bot_manager

        async def _override_db_session() -> AsyncIterator[AsyncSession]:
            async with session_factory() as s:
                yield s

        app.dependency_overrides[get_db_session] = _override_db_session
        headers = {"X-API-Key": "test-phase4-api-key"}
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            try:
                yield client, session_factory, bot_manager, sessions_by_token, headers
            finally:
                await bot_manager.shutdown_all()
                await outer_tx.rollback()


async def _seed_world(session: AsyncSession) -> dict[str, Any]:
    admin = User(telegram_user_id=740001, first_name="Boss")
    staff_u = User(telegram_user_id=740002, first_name="StaffOne")
    user_a = User(telegram_user_id=740003, first_name="张三")
    user_b = User(telegram_user_id=740004, first_name="李四")
    user_frozen = User(
        telegram_user_id=740005, first_name="Frozen", status=UserStatus.FROZEN.value
    )
    session.add_all([admin, staff_u, user_a, user_b, user_frozen])
    await session.flush()

    session.add_all(
        [
            AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value),
            PointAccount(user_id=admin.id, available_balance=Decimal("200.00")),
            PointAccount(user_id=staff_u.id, available_balance=Decimal("5.00")),
            PointAccount(
                user_id=user_a.id,
                available_balance=Decimal("50.00"),
                frozen_balance=Decimal("30.00"),
            ),
            PointAccount(user_id=user_b.id, available_balance=Decimal("0.00")),
            PointAccount(user_id=user_frozen.id, available_balance=Decimal("100.00")),
        ]
    )
    staff = StaffMember(user_id=staff_u.id)
    session.add(staff)
    bot = TelegramBot(
        telegram_bot_id=740101,
        bot_name="GrpBot",
        bot_username="p4_svc_grp_bot",
        bot_type="GROUP_INTERACTION",
        encrypted_token="enc",
    )
    session.add(bot)
    await session.flush()

    group = TelegramGroup(
        telegram_chat_id=-100740101,
        group_name="Alpha P4",
        interaction_bot_id=bot.id,
    )
    session.add(group)
    await session.flush()
    session.add(
        GroupBotConfig(
            group_id=group.id,
            min_packet_amount=Decimal("0.50"),
            max_packet_amount=Decimal("100.00"),
            default_packet_count=5,
            min_packet_count=1,
            max_packet_count=20,
            default_expire_minutes=10,
            min_expire_minutes=1,
            max_expire_minutes=1440,
            participation_balance_threshold=Decimal("50.00"),
            enable_normal_packet=True,
            enable_welfare_packet=True,
            enable_scheduled=True,
        )
    )
    session.add(
        BotAssignment(
            bot_id=bot.id,
            staff_id=staff.id,
            assignment_role=AssignmentRole.PRIMARY.value,
        )
    )
    await session.flush()

    await StaffFundService(session).allocate_funds(
        staff_id=staff.id,
        amount=Decimal("80.00"),
        operator_id=admin.id,
        reason="初始礼包资金",
        idempotency_key="p4-staff-alloc-1",
    )
    return {
        "admin": admin,
        "staff_u": staff_u,
        "staff": staff,
        "user_a": user_a,
        "user_b": user_b,
        "user_frozen": user_frozen,
        "bot": bot,
        "group": group,
    }


async def test_9_step_rules_precision_expiry_staff_fund_and_snapshot(
    db_session: AsyncSession,
) -> None:
    w = await _seed_world(db_session)
    perm = PermissionService(db_session)
    pub = FlakyPublisher()
    pkt_svc = PacketService(db_session, publisher=pub)

    # Step 3 default deny when group_permissions empty
    with pytest.raises(PermissionDeniedError):
        await pkt_svc.create_packet(
            creator_user_id=w["user_a"].id,
            group_id=w["group"].id,
            total_points="10",
            total_count=2,
            idempotency_key="deny-default",
        )

    # Grant PACKET_CREATE to USER, STAFF, ADMIN and WELFARE_PACKET_CREATE to ADMIN
    for role in (GroupRoleName.USER, GroupRoleName.STAFF, GroupRoleName.ADMIN):
        await perm.set_group_permission(
            group_id=w["group"].id,
            permission_code=GroupPermissionCode.PACKET_CREATE,
            effect=PermissionEffect.ALLOW,
            role_name=role,
            operator_id=w["admin"].id,
        )
    await perm.set_group_permission(
        group_id=w["group"].id,
        permission_code=GroupPermissionCode.WELFARE_PACKET_CREATE,
        effect=PermissionEffect.ALLOW,
        role_name=GroupRoleName.ADMIN,
        operator_id=w["admin"].id,
    )

    # Toggle independence: disable normal packet, welfare still allowed
    await GroupService(db_session).update_group_config(
        group_id=w["group"].id,
        payload=GroupConfigUpdateRequest(enable_normal_packet=False),
        operator_id=w["admin"].id,
    )
    with pytest.raises(ConflictError, match="普通红包"):
        await pkt_svc.create_packet(
            creator_user_id=w["user_a"].id,
            group_id=w["group"].id,
            total_points="10",
            total_count=2,
            idempotency_key="toggle-off-normal",
        )
    welfare_pkt = await pkt_svc.create_packet(
        creator_user_id=w["admin"].id,
        group_id=w["group"].id,
        packet_type=PacketType.WELFARE,
        total_points="10.25",
        total_count=2,
        idempotency_key="welfare-allowed-when-normal-off",
    )
    assert welfare_pkt.funding_source_type == FundingSourceType.ADMIN_ACCOUNT
    assert welfare_pkt.status == PacketStatus.ACTIVE

    # Re-enable normal packet
    await GroupService(db_session).update_group_config(
        group_id=w["group"].id,
        payload=GroupConfigUpdateRequest(enable_normal_packet=True),
        operator_id=w["admin"].id,
    )

    # Normal user decimal amount rejected; integer allowed
    with pytest.raises(ValidationError, match="整数"):
        await pkt_svc.create_packet(
            creator_user_id=w["user_a"].id,
            group_id=w["group"].id,
            total_points="10.50",
            total_count=2,
            idempotency_key="user-decimal-rejected",
        )

    # Expiry range 0 / 1441 rejected; 1 / 1440 allowed
    for bad_exp in (0, 1441):
        with pytest.raises(ValidationError):
            await pkt_svc.create_packet(
                creator_user_id=w["user_a"].id,
                group_id=w["group"].id,
                total_points="10",
                total_count=2,
                expire_minutes=bad_exp,
                idempotency_key=f"bad-exp-{bad_exp}",
            )

    # Min single share 0.01 check (0.50 for 60? max count is 20 -> temporarily widen? test 0.50 / 100 or min_amount=0.05)
    await GroupService(db_session).update_group_config(
        group_id=w["group"].id,
        payload=GroupConfigUpdateRequest(
            min_packet_amount=Decimal("0.05"),
            max_packet_count=20,
        ),
        operator_id=w["admin"].id,
    )
    with pytest.raises(ValidationError, match="0.01"):
        await pkt_svc.create_packet(
            creator_user_id=w["admin"].id,
            group_id=w["group"].id,
            total_points="0.05",
            total_count=10,
            idempotency_key="min-share-fail",
        )

    # Frozen user blocked at Step 3 by PermissionService (active status enforced)
    await perm.set_group_permission(
        group_id=w["group"].id,
        permission_code=GroupPermissionCode.PACKET_CREATE,
        effect=PermissionEffect.ALLOW,
        user_id=w["user_frozen"].id,
        operator_id=w["admin"].id,
    )
    with pytest.raises(PermissionDeniedError):
        await pkt_svc.create_packet(
            creator_user_id=w["user_frozen"].id,
            group_id=w["group"].id,
            total_points="10",
            total_count=2,
            idempotency_key="frozen-create-fail",
        )
    # Frozen user blocked from claiming with AccountFrozenError
    with pytest.raises(AccountFrozenError):
        await ClaimService(db_session, publisher=pub).claim_packet(
            packet_id=welfare_pkt.id,
            claimer_user_id=w["user_frozen"].id,
            idempotency_key="frozen-claim-fail",
        )

    # Staff normal packet allows 2 decimals and DEFAULTS to STAFF_FUND_ACCOUNT (personal 5.00 untouched)
    staff_pkt = await pkt_svc.create_packet(
        creator_user_id=w["staff_u"].id,
        group_id=w["group"].id,
        total_points="12.34",
        total_count=2,
        expire_minutes=1,
        idempotency_key="staff-default-fund",
    )
    assert staff_pkt.funding_source_type == FundingSourceType.STAFF_FUND_ACCOUNT
    staff_fund = (
        await db_session.execute(
            select(StaffFundAccount).where(StaffFundAccount.staff_id == w["staff"].id)
        )
    ).scalar_one()
    staff_personal = (
        await db_session.execute(
            select(PointAccount).where(PointAccount.user_id == w["staff_u"].id)
        )
    ).scalar_one()
    assert staff_fund.available_balance == Decimal("67.66")
    assert staff_personal.available_balance == Decimal("5.00")

    # Config snapshot immutability: change group threshold to 999.00 after creation
    await GroupService(db_session).update_group_config(
        group_id=w["group"].id,
        payload=GroupConfigUpdateRequest(participation_balance_threshold=Decimal("999.00")),
        operator_id=w["admin"].id,
    )
    assert Decimal(staff_pkt.config_snapshot["participation_balance_threshold"]) == Decimal("50.00")

    # Welfare packet exempts participation threshold (user_b has 0.00!) and credits directly
    claim_svc = ClaimService(db_session, publisher=pub)
    w_claim = await claim_svc.claim_packet(
        packet_id=welfare_pkt.id,
        claimer_user_id=w["user_b"].id,
        idempotency_key="w-claim-user-b",
    )
    assert w_claim.claim_status == ClaimStatus.RELEASED
    assert w_claim.released_at == w_claim.claimed_at
    user_b_acct = (
        await db_session.execute(select(PointAccount).where(PointAccount.user_id == w["user_b"].id))
    ).scalar_one()
    assert user_b_acct.available_balance == w_claim.claim_points
    assert user_b_acct.frozen_balance == Decimal("0.00")

    # Normal packet strict threshold check: user_a has available=50.00, frozen=30.00, snapshot threshold=50.00
    # Strict `>` required -> available==50.00 MUST be rejected (frozen ignored!)
    with pytest.raises(InsufficientBalanceError):
        await claim_svc.claim_packet(
            packet_id=staff_pkt.id,
            claimer_user_id=w["user_a"].id,
            idempotency_key="norm-claim-eq-threshold",
        )

    # Admin (200.00 - 10.25 = 189.75 > 50.00) claims -> direct credit, RELEASED, INTERACTION_ACTIVE logged
    a_claim = await claim_svc.claim_packet(
        packet_id=staff_pkt.id,
        claimer_user_id=w["admin"].id,
        idempotency_key="norm-claim-admin",
    )
    assert a_claim.claim_status == ClaimStatus.RELEASED
    # Duplicate claim rejected
    with pytest.raises(ConflictError, match="已经领取"):
        await claim_svc.claim_packet(
            packet_id=staff_pkt.id,
            claimer_user_id=w["admin"].id,
            idempotency_key="norm-claim-admin-dup2",
        )
    # Creator claiming own packet once (after topping staff personal? staff fund used, admin allowed)
    # Snapshot immutability: rename admin first_name; claim record still shows "Boss"
    w["admin"].first_name = "RenamedBoss"
    await db_session.flush()
    claims_list = await claim_svc.list_packet_claims(staff_pkt.id)
    assert claims_list.items[0].first_name_snapshot == "Boss"
    assert "RenamedBoss" not in claims_list.items[0].display_text
    assert "740001" not in claims_list.items[0].display_text

    # Interaction active log recorded
    ia_count = int(
        (
            await db_session.execute(
                select(func.count(UserActivityLog.id)).where(
                    UserActivityLog.user_id == w["admin"].id,
                    UserActivityLog.activity_type == ActivityType.INTERACTION_ACTIVE.value,
                )
            )
        ).scalar_one()
    )
    assert ia_count == 1

    # Creator claims own welfare packet once (allowed)
    own_w_claim = await claim_svc.claim_packet(
        packet_id=welfare_pkt.id,
        claimer_user_id=w["admin"].id,
        idempotency_key="creator-self-claim",
    )
    assert own_w_claim.packet_status == PacketStatus.COMPLETED


async def test_scheduled_pre_freeze_cancel_publish_retry_and_expiry_refunds(
    db_engine: AsyncEngine,
) -> None:
    """Verify exact retry intervals (2s, 5s, 10s), exhaustion refunds, scheduled cancel/publish, and expiry."""
    async with db_engine.connect() as conn:
        outer_tx = await conn.begin()
        sf = async_sessionmaker(
            bind=conn,
            class_=AsyncSession,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        try:
            async with sf() as s:
                w = await _seed_world(s)
                perm = PermissionService(s)
                for role in (GroupRoleName.USER, GroupRoleName.STAFF, GroupRoleName.ADMIN):
                    await perm.set_group_permission(
                        group_id=w["group"].id,
                        permission_code=GroupPermissionCode.PACKET_CREATE,
                        effect=PermissionEffect.ALLOW,
                        role_name=role,
                        operator_id=w["admin"].id,
                    )
                await perm.set_group_permission(
                    group_id=w["group"].id,
                    permission_code=GroupPermissionCode.WELFARE_PACKET_CREATE,
                    effect=PermissionEffect.ALLOW,
                    role_name=GroupRoleName.ADMIN,
                    operator_id=w["admin"].id,
                )
                await GroupService(s).update_group_config(
                    group_id=w["group"].id,
                    payload=GroupConfigUpdateRequest(
                        participation_balance_threshold=Decimal("0.00")
                    ),
                    operator_id=w["admin"].id,
                )
                admin_id = w["admin"].id
                staff_u_id = w["staff_u"].id
                staff_id = w["staff"].id
                user_a_id = w["user_a"].id
                group_id = w["group"].id

            t0 = datetime(2026, 12, 27, 10, 0, 0, tzinfo=UTC)

            # 1. Scheduled packet pre-freezes user balance & cancel unfreezes cleanly
            async with sf() as s:
                sched_cancel = await PacketService(s).create_packet(
                    creator_user_id=user_a_id,
                    group_id=group_id,
                    total_points="20",
                    total_count=2,
                    scheduled_at=t0 + timedelta(minutes=5),
                    idempotency_key="sched-cancel-1",
                    now=t0,
                )
                assert sched_cancel.status == PacketStatus.SCHEDULED
                acct = (
                    await s.execute(select(PointAccount).where(PointAccount.user_id == user_a_id))
                ).scalar_one()
                assert acct.available_balance == Decimal("30.00")
                assert acct.frozen_balance == Decimal("50.00")  # 30 existing + 20 pre-freeze

                cancel_res = await PacketService(s).cancel_scheduled_packet(
                    packet_id=sched_cancel.id,
                    actor_user_id=user_a_id,
                )
                assert cancel_res.status == PacketStatus.CANCELLED
                assert cancel_res.refunded_points == Decimal("20.00")
                acct = (
                    await s.execute(select(PointAccount).where(PointAccount.user_id == user_a_id))
                ).scalar_one()
                assert acct.available_balance == Decimal("50.00")
                assert acct.frozen_balance == Decimal("30.00")
                tasks = await TaskRepository(s).list_tasks_for_reference(sched_cancel.id)
                assert tasks[0].task_status == ScheduledTaskStatus.CANCELLED.value

            # 2. Scheduled staff packet due publish consumes pre-freeze via PacketTaskProcessor
            ok_pub = FlakyPublisher(fail_times=0)
            async with sf() as s:
                sched_pub = await PacketService(s, publisher=ok_pub).create_packet(
                    creator_user_id=staff_u_id,
                    group_id=group_id,
                    total_points="15.00",
                    total_count=2,
                    expire_minutes=5,
                    scheduled_at=t0 + timedelta(minutes=1),
                    idempotency_key="sched-pub-1",
                    now=t0,
                )
                sfund = (
                    await s.execute(
                        select(StaffFundAccount).where(StaffFundAccount.staff_id == staff_id)
                    )
                ).scalar_one()
                assert sfund.available_balance == Decimal("65.00")
                assert sfund.frozen_balance == Decimal("15.00")

            proc_ok = PacketTaskProcessor(session_factory=sf, publisher=ok_pub)
            res = await proc_ok.process_due_tasks(now=t0 + timedelta(minutes=2))
            assert res["completed"] == 1
            async with sf() as s:
                pkt = await PacketService(s).get_packet(sched_pub.id)
                assert pkt.status == PacketStatus.ACTIVE
                sfund = (
                    await s.execute(
                        select(StaffFundAccount).where(StaffFundAccount.staff_id == staff_id)
                    )
                ).scalar_one()
                assert sfund.available_balance == Decimal("65.00")
                assert sfund.frozen_balance == Decimal("0.00")

            # 3. Transient failure (fails 2 times, succeeds on 3rd attempt / retry #2)
            flaky_ok = FlakyPublisher(fail_times=2)
            async with sf() as s:
                transient_pkt = await PacketService(s, publisher=flaky_ok).create_packet(
                    creator_user_id=admin_id,
                    group_id=group_id,
                    packet_type=PacketType.WELFARE,
                    total_points="10.00",
                    total_count=2,
                    idempotency_key="transient-retry-1",
                    now=t0,
                )
                assert transient_pkt.status == PacketStatus.PUBLISHING
                assert transient_pkt.retry_count == 1
                tasks = await TaskRepository(s).list_tasks_for_reference(transient_pkt.id)
                assert (tasks[0].scheduled_at - t0) == timedelta(seconds=2)

            proc_flaky = PacketTaskProcessor(session_factory=sf, publisher=flaky_ok)
            await proc_flaky.process_due_tasks(now=t0 + timedelta(seconds=2))
            async with sf() as s:
                pkt = await PacketService(s).get_packet(transient_pkt.id)
                assert pkt.status == PacketStatus.PUBLISHING
                assert pkt.retry_count == 2
                tasks = await TaskRepository(s).list_tasks_for_reference(transient_pkt.id)
                assert (tasks[1].scheduled_at - (t0 + timedelta(seconds=2))) == timedelta(seconds=5)

            await proc_flaky.process_due_tasks(now=t0 + timedelta(seconds=7))
            async with sf() as s:
                pkt = await PacketService(s).get_packet(transient_pkt.id)
                assert pkt.status == PacketStatus.ACTIVE
                assert pkt.telegram_message_id is not None

            # 4. Exhausted failure (initial + 3 retries at 2s, 5s, 10s) -> full refund to STAFF_FUND_ACCOUNT
            always_fail = FlakyPublisher(fail_times=10)
            async with sf() as s:
                fail_pkt = await PacketService(s, publisher=always_fail).create_packet(
                    creator_user_id=staff_u_id,
                    group_id=group_id,
                    total_points="25.00",
                    total_count=2,
                    idempotency_key="exhaust-staff-1",
                    now=t0,
                )
                assert fail_pkt.status == PacketStatus.PUBLISHING
                assert fail_pkt.retry_count == 1
            proc_fail = PacketTaskProcessor(session_factory=sf, publisher=always_fail)
            await proc_fail.process_due_tasks(now=t0 + timedelta(seconds=2))
            await proc_fail.process_due_tasks(now=t0 + timedelta(seconds=7))
            async with sf() as s:
                tasks = await TaskRepository(s).list_tasks_for_reference(fail_pkt.id)
                assert [t.payload["delay_seconds"] for t in tasks] == [2, 5, 10]
            await proc_fail.process_due_tasks(now=t0 + timedelta(seconds=17))
            async with sf() as s:
                pkt = await PacketService(s).get_packet(fail_pkt.id)
                assert pkt.status == PacketStatus.PUBLISH_FAILED
                assert pkt.retry_count == 3
                sfund = (
                    await s.execute(
                        select(StaffFundAccount).where(StaffFundAccount.staff_id == staff_id)
                    )
                ).scalar_one()
                assert sfund.available_balance == Decimal("65.00")  # 25.00 refunded!

            # 5. Partially claimed packet expires -> exact unclaimed remainder refunded once only (idempotent)
            async with sf() as s:
                clm = await ClaimService(s, publisher=ok_pub).claim_packet(
                    packet_id=sched_pub.id,
                    claimer_user_id=user_a_id,
                    idempotency_key="exp-partial-claim",
                    now=t0 + timedelta(minutes=3),
                )
                expected_refund = (Decimal("15.00") - clm.claim_points).quantize(Decimal("0.01"))

            await proc_ok.process_due_tasks(now=t0 + timedelta(minutes=10))
            async with sf() as s:
                pkt = await PacketService(s).get_packet(sched_pub.id)
                assert pkt.status == PacketStatus.REFUNDED
                sfund = (
                    await s.execute(
                        select(StaffFundAccount).where(StaffFundAccount.staff_id == staff_id)
                    )
                ).scalar_one()
                assert sfund.available_balance == (Decimal("65.00") + expected_refund).quantize(
                    Decimal("0.01")
                )
                # Duplicate expire call is idempotent (0 extra refund)
                dup_exp = await PacketService(s, publisher=ok_pub).expire_packet(
                    sched_pub.id, now=t0 + timedelta(minutes=12)
                )
                assert dup_exp.is_duplicate is True
                assert dup_exp.refunded_points == Decimal("0.00")
        finally:
            await outer_tx.rollback()


async def test_packets_rest_api_and_bot_flows(phase4_env: Any) -> None:
    client, session_factory, bot_manager, sessions_by_token, headers = phase4_env

    async with session_factory() as s:
        admin = User(telegram_user_id=840001, first_name="P4Admin")
        claimer = User(telegram_user_id=840002, first_name="P4Claimer")
        s.add_all([admin, claimer])
        await s.flush()
        s.add_all(
            [
                AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value),
                PointAccount(user_id=admin.id, available_balance=Decimal("100.00")),
                PointAccount(user_id=claimer.id, available_balance=Decimal("20.00")),
            ]
        )
        await s.commit()
        admin_id, claimer_id = admin.id, claimer.id

    op_headers = {**headers, "X-Operator-User-Id": str(admin_id)}
    mgmt_bot_id = (
        await client.post(
            "/api/v1/bots",
            headers=op_headers,
            json={"bot_type": "MANAGEMENT", "token": P4_TOKENS["mgmt"], "auto_start": True},
        )
    ).json()["id"]
    grp_bot_id = (
        await client.post(
            "/api/v1/bots",
            headers=op_headers,
            json={"bot_type": "GROUP_INTERACTION", "token": P4_TOKENS["grp1"], "auto_start": True},
        )
    ).json()["id"]
    group_id = (
        await client.post(
            "/api/v1/groups",
            headers=op_headers,
            json={
                "telegram_chat_id": -100840011,
                "group_name": "P4 API Group",
                "interaction_bot_id": grp_bot_id,
            },
        )
    ).json()["id"]

    # Configure group permission via REST API (threshold defaults to 0.00 -> exempt)
    assert (
        await client.put(
            f"/api/v1/groups/{group_id}/permissions",
            headers=op_headers,
            json={
                "role_name": "ADMIN",
                "permission_code": "PACKET_CREATE",
                "effect": "ALLOW",
            },
        )
    ).status_code == 200
    assert (
        await client.put(
            f"/api/v1/groups/{group_id}/permissions",
            headers=op_headers,
            json={
                "role_name": "ADMIN",
                "permission_code": "WELFARE_PACKET_CREATE",
                "effect": "ALLOW",
            },
        )
    ).status_code == 200

    # Create & auto-publish packet via REST API
    create_resp = await client.post(
        "/api/v1/packets",
        headers={**op_headers, "X-Idempotency-Key": "api-pkt-1"},
        json={
            "group_id": group_id,
            "packet_type": "NORMAL",
            "total_points": "10.00",
            "total_count": 2,
        },
    )
    assert create_resp.status_code == 201
    pkt_data = create_resp.json()
    packet_id = pkt_data["id"]
    assert pkt_data["status"] == "ACTIVE"
    assert pkt_data["telegram_message_id"] is not None
    assert "840001" not in pkt_data["creator_public_display"]

    # Claim via REST API
    claim_resp = await client.post(
        f"/api/v1/packets/{packet_id}/claims",
        headers={
            **headers,
            "X-Telegram-User-Id": "840002",
            "X-Idempotency-Key": "api-claim-1",
        },
    )
    assert claim_resp.status_code == 200
    assert claim_resp.json()["claim_status"] == "RELEASED"
    assert "*****2 · P4Claimer" in claim_resp.json()["public_display"]

    # Public claims list never leaks raw telegram_user_id
    claims_resp = await client.get(f"/api/v1/packets/{packet_id}/claims", headers=headers)
    assert claims_resp.status_code == 200
    assert "840002" not in claims_resp.text

    # Group Bot webhook: [查看进度] & [立即领取]
    async with session_factory() as s:
        grp_wh = (await s.get(TelegramBot, grp_bot_id)).webhook_secret
        mgmt_wh = (await s.get(TelegramBot, mgmt_bot_id)).webhook_secret

    assert (
        await client.post(
            f"/webhooks/telegram/{grp_bot_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": grp_wh},
            json={
                "update_id": 1,
                "callback_query": {
                    "id": "g-cb-prog",
                    "from": {"id": 840001, "is_bot": False, "first_name": "P4Admin"},
                    "chat_instance": "ci-g",
                    "data": f"grp:pkt:progress:{packet_id}",
                    "message": {
                        "message_id": 1,
                        "date": 1735266000,
                        "chat": {"id": -100840011, "type": "supergroup", "title": "P4 API Group"},
                        "text": "pkt",
                    },
                },
            },
        )
    ).status_code == 200
    assert (
        await client.post(
            f"/webhooks/telegram/{grp_bot_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": grp_wh},
            json={
                "update_id": 2,
                "callback_query": {
                    "id": "g-cb-claim",
                    "from": {"id": 840001, "is_bot": False, "first_name": "P4Admin"},
                    "chat_instance": "ci-g",
                    "data": f"grp:pkt:claim:{packet_id}",
                    "message": {
                        "message_id": 1,
                        "date": 1735266001,
                        "chat": {"id": -100840011, "type": "supergroup", "title": "P4 API Group"},
                        "text": "pkt",
                    },
                },
            },
        )
    ).status_code == 200
    grp_session = sessions_by_token[P4_TOKENS["grp1"]]
    assert any("*****2 · P4Claimer" in m.text for m in grp_session.sent_messages)
    assert any("领取成功" in (a.text or "") for a in grp_session.answers)

    # Management Bot webhook: welfare creation flow
    mgmt_sender = {"id": 840001, "is_bot": False, "first_name": "P4Admin"}
    for upd_id, cb_data in [(10, "mgmt:welfare"), (11, "mgmt:welfare:create"), (12, f"mgmt:welfare:grp:{group_id}")]:
        assert (
            await client.post(
                f"/webhooks/telegram/{mgmt_bot_id}",
                headers={"X-Telegram-Bot-Api-Secret-Token": mgmt_wh},
                json={
                    "update_id": upd_id,
                    "callback_query": {
                        "id": f"m-cb-{upd_id}",
                        "from": mgmt_sender,
                        "chat_instance": "ci-m",
                        "data": cb_data,
                        "message": {
                            "message_id": upd_id,
                            "date": 1735266010,
                            "chat": {"id": 840001, "type": "private"},
                            "text": "admin",
                        },
                    },
                },
            )
        ).status_code == 200
    for upd_id, txt in [(13, "6.50"), (14, "3")]:
        assert (
            await client.post(
                f"/webhooks/telegram/{mgmt_bot_id}",
                headers={"X-Telegram-Bot-Api-Secret-Token": mgmt_wh},
                json={
                    "update_id": upd_id,
                    "message": {
                        "message_id": upd_id,
                        "date": 1735266015,
                        "chat": {"id": 840001, "type": "private"},
                        "from": mgmt_sender,
                        "text": txt,
                    },
                },
            )
        ).status_code == 200
    mgmt_session = sessions_by_token[P4_TOKENS["mgmt"]]
    preview_msg = mgmt_session.sent_messages[-1]
    assert "ADMIN_ACCOUNT" in preview_msg.text
    confirm_cb = preview_msg.reply_markup.model_dump()["inline_keyboard"][0][0]["callback_data"]  # type: ignore[union-attr]
    assert re.match(r"^mgmt:welfare:confirm:[0-9a-f]+$", confirm_cb)
    assert (
        await client.post(
            f"/webhooks/telegram/{mgmt_bot_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": mgmt_wh},
            json={
                "update_id": 15,
                "callback_query": {
                    "id": "m-cb-15",
                    "from": mgmt_sender,
                    "chat_instance": "ci-m",
                    "data": confirm_cb,
                    "message": {
                        "message_id": 15,
                        "date": 1735266020,
                        "chat": {"id": 840001, "type": "private"},
                        "text": "admin",
                    },
                },
            },
        )
    ).status_code == 200
    assert any("福利红包已提交" in m.text for m in mgmt_session.sent_messages)
