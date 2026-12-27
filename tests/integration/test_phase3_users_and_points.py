"""Integration tests for Phase 3: unified identity, points ledger, all 10 ADMIN_DEDUCT cases, APIs, and Bots."""

from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import re
from typing import Any

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import DeleteWebhook, SendMessage, SetWebhook, TelegramMethod
from aiogram.methods.base import TelegramType
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.bots.manager import BotManager
from app.bots.telegram_client import TelegramBotIdentity
from app.config import Settings
from app.core.database import create_session_factory, get_db_session
from app.core.exceptions import (
    AccountFrozenError,
    InsufficientBalanceError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.security import TokenCipher, generate_encryption_key
from app.main import create_app
from app.models import (
    AdminAuditLog,
    AdminPermission,
    AdminUser,
    GiftRound,
    PointAccount,
    PointTransaction,
    RedPacket,
    RedPacketClaim,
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
    ClaimStatus,
    NextRoundStatus,
    PacketStatus,
    PermissionEffect,
    PointTransactionType,
    RoundStatus,
    UserStatus,
)
from app.repositories.audit_repository import AuditRepository
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.user_service import UserService


class FakeVerifier:
    def __init__(self, identities: dict[str, TelegramBotIdentity]) -> None:
        self._identities = identities

    async def verify_token(self, raw_token: str) -> TelegramBotIdentity:
        if raw_token not in self._identities:
            raise ValidationError("Invalid Telegram Bot token")
        return self._identities[raw_token]


class RecordingSession(BaseSession):
    """Offline aiogram session recording all outgoing SendMessage calls."""

    def __init__(self) -> None:
        super().__init__()
        self.sent_messages: list[SendMessage] = []

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,
    ) -> Any:
        if isinstance(method, (SetWebhook, DeleteWebhook)):
            return True
        if isinstance(method, SendMessage):
            self.sent_messages.append(method)
            return {
                "message_id": len(self.sent_messages),
                "date": 1735266000,
                "chat": {
                    "id": method.chat_id,
                    "type": "private" if method.chat_id > 0 else "supergroup",
                },
                "text": method.text,
            }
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


class RecordingNotifier:
    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.notifications: list[tuple[int, str]] = []

    async def notify_user(self, telegram_user_id: int, text: str) -> bool:
        if self.should_fail:
            raise RuntimeError("Telegram delivery failed")
        self.notifications.append((telegram_user_id, text))
        return True


P3_TOKENS = {
    "mgmt": "300001:AAFakeMgmt_00000000000000000000001",
    "user": "300002:AAFakeUser_00000000000000000000002",
    "grp1": "300011:AAFakeGrp1_00000000000000000000011",
}


@pytest_asyncio.fixture
async def phase3_env(
    settings: Settings,
    db_engine: AsyncEngine,
    redis_client: Redis,
) -> AsyncIterator[
    tuple[
        AsyncClient,
        async_sessionmaker[AsyncSession],
        BotManager,
        dict[str, RecordingSession],
        dict[str, str],
    ]
]:
    cipher = TokenCipher(generate_encryption_key())
    verifier = FakeVerifier(
        {
            P3_TOKENS["mgmt"]: TelegramBotIdentity(300001, "P3Mgmt", "p3_mgmt_bot"),
            P3_TOKENS["user"]: TelegramBotIdentity(300002, "P3User", "p3_user_bot"),
            P3_TOKENS["grp1"]: TelegramBotIdentity(300011, "P3Grp1", "p3_grp1_bot"),
        }
    )
    sessions_by_token: dict[str, RecordingSession] = {}

    def _bot_factory(token: str) -> Bot:
        rec = RecordingSession()
        sessions_by_token[token] = rec
        return Bot(token=token, session=rec)

    test_settings = settings.model_copy(
        update={
            "api_secret_key": "test-phase3-api-key",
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
        headers = {"X-API-Key": "test-phase3-api-key"}
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            try:
                yield client, session_factory, bot_manager, sessions_by_token, headers
            finally:
                await bot_manager.shutdown_all()
                await outer_tx.rollback()


async def _seed_admin_and_target(
    session: AsyncSession,
    *,
    grant_perm: bool = True,
    deduct_perm: bool = True,
) -> tuple[User, User, User]:
    super_admin = User(telegram_user_id=810001, first_name="SuperAdmin", username="super_p3")
    unauth_admin = User(telegram_user_id=810002, first_name="NoPermAdmin", username="noperm_p3")
    target = User(telegram_user_id=810010, first_name="Alice", username="alice_p3")
    session.add_all([super_admin, unauth_admin, target])
    await session.flush()

    session.add_all(
        [
            AdminUser(user_id=super_admin.id, admin_role=AdminRole.SUPER_ADMIN.value),
            AdminUser(user_id=unauth_admin.id, admin_role=AdminRole.ADMIN.value),
            PointAccount(user_id=super_admin.id),
            PointAccount(user_id=unauth_admin.id),
            PointAccount(user_id=target.id),
        ]
    )
    await session.flush()

    perm = PermissionService(session)
    if grant_perm:
        await perm.set_admin_permission(
            permission_code=AdminPermissionCode.POINT_GRANT,
            effect=PermissionEffect.ALLOW,
            user_id=super_admin.id,
            operator_id=super_admin.id,
        )
    if deduct_perm:
        await perm.set_admin_permission(
            permission_code=AdminPermissionCode.POINT_DEDUCT,
            effect=PermissionEffect.ALLOW,
            user_id=super_admin.id,
            operator_id=super_admin.id,
        )
    return super_admin, unauth_admin, target


async def test_all_10_mandatory_admin_deduct_cases_and_ledger_primitives(
    db_session: AsyncSession,
) -> None:
    admin, unauth_admin, target = await _seed_admin_and_target(db_session)
    notifier = RecordingNotifier()
    pts = PointService(db_session, notifier=notifier)

    # Initial grant (100.50) + freeze 40.00 -> available 60.50, frozen 40.00
    grant_res = await pts.admin_grant_points(
        operator_id=admin.id,
        user_id=target.id,
        amount=Decimal("100.50"),
        reason="初始测试积分",
        idempotency_key="seed-grant-1",
    )
    assert grant_res.account.available_balance == Decimal("100.50")
    assert grant_res.audit_log_id is not None
    assert grant_res.user_notified is True

    # Duplicate grant is idempotent
    grant_dup = await pts.admin_grant_points(
        operator_id=admin.id,
        user_id=target.id,
        amount=Decimal("100.50"),
        reason="初始测试积分",
        idempotency_key="seed-grant-1",
    )
    assert grant_dup.is_duplicate is True
    assert grant_dup.account.available_balance == Decimal("100.50")

    # Freeze 40.00 -> available 60.50, frozen 40.00, total 100.50
    freeze_res = await pts.freeze_available_points(
        user_id=target.id,
        amount=Decimal("40.00"),
        transaction_type=PointTransactionType.SCHEDULED_PACKET_FREEZE,
        idempotency_key="seed-freeze-1",
        reason="测试冻结",
    )
    assert freeze_res.account.available_balance == Decimal("60.50")
    assert freeze_res.account.frozen_balance == Decimal("40.00")
    assert freeze_res.account.total_balance == Decimal("100.50")

    # Case 1: Normal deduct (15.25) -> negative ledger, audit transaction_id, user notification
    deduct_ok = await pts.admin_deduct_points(
        operator_id=admin.id,
        user_id=target.id,
        amount=Decimal("15.25"),
        reason="误发纠正",
        idempotency_key="deduct-ok-1",
    )
    assert deduct_ok.transaction.transaction_type == PointTransactionType.ADMIN_DEDUCT
    assert deduct_ok.transaction.amount == Decimal("-15.25")
    assert deduct_ok.transaction.operator_id == admin.id
    assert deduct_ok.transaction.reason == "误发纠正"
    assert deduct_ok.transaction.available_before == Decimal("60.50")
    assert deduct_ok.transaction.available_after == Decimal("45.25")
    assert deduct_ok.transaction.frozen_before == Decimal("40.00")
    assert deduct_ok.transaction.frozen_after == Decimal("40.00")
    assert deduct_ok.account.available_balance == Decimal("45.25")
    assert deduct_ok.account.frozen_balance == Decimal("40.00")
    assert deduct_ok.user_notified is True
    assert len(notifier.notifications) == 2

    audit_row = await db_session.get(AdminAuditLog, deduct_ok.audit_log_id)
    assert audit_row is not None
    assert audit_row.action_type == "ADMIN_DEDUCT"
    assert audit_row.transaction_id == deduct_ok.transaction.id

    # Case 1b: Notification failure must NOT roll back committed deduction
    failing_pts = PointService(db_session, notifier=RecordingNotifier(should_fail=True))
    deduct_no_notify = await failing_pts.admin_deduct_points(
        operator_id=admin.id,
        user_id=target.id,
        amount=Decimal("5.25"),
        reason="通知失败不回滚",
        idempotency_key="deduct-ok-notify-fail",
    )
    assert deduct_no_notify.user_notified is False
    assert deduct_no_notify.account.available_balance == Decimal("40.00")

    before_tx_count = int(
        (
            await db_session.execute(
                select(func.count(PointTransaction.id)).where(
                    PointTransaction.user_id == target.id
                )
            )
        ).scalar_one()
    )

    # Case 2: Amount > available_balance + frozen_balance
    with pytest.raises(InsufficientBalanceError):
        await pts.admin_deduct_points(
            operator_id=admin.id,
            user_id=target.id,
            amount=Decimal("200.00"),
            reason="超额扣除",
            idempotency_key="deduct-fail-over-total",
        )

    # Case 3: Attempt deducting frozen balance (40.00 < 50.00 <= 40.00 + 40.00)
    with pytest.raises(InsufficientBalanceError, match="冻结积分"):
        await pts.admin_deduct_points(
            operator_id=admin.id,
            user_id=target.id,
            amount=Decimal("50.00"),
            reason="尝试扣除冻结积分",
            idempotency_key="deduct-fail-frozen",
        )

    # Case 4: Zero amount
    with pytest.raises(ValidationError):
        await pts.admin_deduct_points(
            operator_id=admin.id,
            user_id=target.id,
            amount=Decimal("0.00"),
            reason="零元扣除",
            idempotency_key="deduct-fail-zero",
        )

    # Case 5: Negative amount
    with pytest.raises(ValidationError):
        await pts.admin_deduct_points(
            operator_id=admin.id,
            user_id=target.id,
            amount=Decimal("-10.00"),
            reason="负数扣除",
            idempotency_key="deduct-fail-neg",
        )

    # Case 6: > 2 decimal places
    with pytest.raises(ValidationError):
        await pts.admin_deduct_points(
            operator_id=admin.id,
            user_id=target.id,
            amount="1.234",
            reason="三位小数",
            idempotency_key="deduct-fail-scale",
        )

    # Case 7: Empty / blank reason
    with pytest.raises(ValidationError):
        await pts.admin_deduct_points(
            operator_id=admin.id,
            user_id=target.id,
            amount=Decimal("1.00"),
            reason="   ",
            idempotency_key="deduct-fail-reason",
        )

    # Case 8: Unauthorized admin (no POINT_DEDUCT permission)
    with pytest.raises(PermissionDeniedError):
        await pts.admin_deduct_points(
            operator_id=unauth_admin.id,
            user_id=target.id,
            amount=Decimal("1.00"),
            reason="无权限尝试",
            idempotency_key="deduct-fail-unauth",
        )

    # Verify zero failed ledger rows created across cases 2-8
    after_tx_count = int(
        (
            await db_session.execute(
                select(func.count(PointTransaction.id)).where(
                    PointTransaction.user_id == target.id
                )
            )
        ).scalar_one()
    )
    assert after_tx_count == before_tx_count

    # Case 9: Duplicate confirmation click / same idempotency_key deducts once only
    deduct_dup = await pts.admin_deduct_points(
        operator_id=admin.id,
        user_id=target.id,
        amount=Decimal("15.25"),
        reason="误发纠正",
        idempotency_key="deduct-ok-1",
    )
    assert deduct_dup.is_duplicate is True
    assert deduct_dup.transaction.id == deduct_ok.transaction.id
    assert deduct_dup.account.available_balance == Decimal("40.00")
    assert deduct_dup.account.frozen_balance == Decimal("40.00")

    # Release frozen points -> available 80.00, frozen 0.00
    rel = await pts.release_frozen_points(
        user_id=target.id,
        amount=Decimal("40.00"),
        transaction_type=PointTransactionType.CLAIM_RELEASE,
        idempotency_key="seed-release-1",
    )
    assert rel.account.available_balance == Decimal("80.00")
    assert rel.account.frozen_balance == Decimal("0.00")


async def test_admin_deduct_case_10_db_failure_rolls_back_atomically(
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case 10: Real DB transaction rollback when audit write fails after ledger flush."""
    session_factory = create_session_factory(db_engine)
    admin_id: int | None = None
    target_id: int | None = None

    try:
        async with session_factory() as s:
            admin = User(telegram_user_id=820001, first_name="RollbackAdmin")
            target = User(telegram_user_id=820002, first_name="RollbackTarget")
            s.add_all([admin, target])
            await s.flush()
            admin_id, target_id = admin.id, target.id
            s.add_all(
                [
                    AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value),
                    PointAccount(user_id=admin.id),
                    PointAccount(user_id=target.id, available_balance=Decimal("50.00")),
                ]
            )
            await s.flush()
            perm = PermissionService(s)
            await perm.set_admin_permission(
                permission_code=AdminPermissionCode.POINT_DEDUCT,
                effect=PermissionEffect.ALLOW,
                user_id=admin.id,
                operator_id=admin.id,
            )

        async def _boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("Simulated audit DB failure")

        monkeypatch.setattr(AuditRepository, "record", _boom)

        async with session_factory() as s:
            with pytest.raises(RuntimeError, match="Simulated audit DB failure"):
                await PointService(s).admin_deduct_points(
                    operator_id=admin_id,
                    user_id=target_id,
                    amount=Decimal("20.00"),
                    reason="事务回滚验证",
                    idempotency_key="deduct-case-10-rollback",
                )

        async with session_factory() as verify_s:
            acct = (
                await verify_s.execute(
                    select(PointAccount).where(PointAccount.user_id == target_id)
                )
            ).scalar_one()
            assert acct.available_balance == Decimal("50.00")
            tx_count = int(
                (
                    await verify_s.execute(
                        select(func.count(PointTransaction.id)).where(
                            PointTransaction.user_id == target_id
                        )
                    )
                ).scalar_one()
            )
            assert tx_count == 0
    finally:
        if target_id is not None or admin_id is not None:
            async with session_factory() as cleanup:
                uids = [uid for uid in (admin_id, target_id) if uid is not None]
                await cleanup.execute(
                    AdminAuditLog.__table__.delete().where(AdminAuditLog.operator_id.in_(uids))
                )
                await cleanup.execute(
                    PointTransaction.__table__.delete().where(PointTransaction.user_id.in_(uids))
                )
                await cleanup.execute(
                    AdminPermission.__table__.delete().where(AdminPermission.user_id.in_(uids))
                )
                await cleanup.execute(
                    PointAccount.__table__.delete().where(PointAccount.user_id.in_(uids))
                )
                await cleanup.execute(
                    AdminUser.__table__.delete().where(AdminUser.user_id.in_(uids))
                )
                await cleanup.execute(User.__table__.delete().where(User.id.in_(uids)))
                await cleanup.commit()


async def test_freeze_unfreeze_and_frozen_user_restrictions(db_session: AsyncSession) -> None:
    admin, _, target = await _seed_admin_and_target(db_session)
    user_svc = UserService(db_session)
    pts = PointService(db_session)

    await pts.admin_grant_points(
        operator_id=admin.id,
        user_id=target.id,
        amount=Decimal("25.00"),
        reason="冻结前发放",
        idempotency_key="freeze-test-grant",
    )

    frozen_detail = await user_svc.freeze_user(
        user_id=target.id,
        operator_id=admin.id,
        reason="风险排查",
    )
    assert frozen_detail.status == UserStatus.FROZEN
    assert frozen_detail.frozen_reason == "风险排查"

    # Frozen user blocked from spending/freezing points
    with pytest.raises(AccountFrozenError):
        await pts.debit_available_points(
            user_id=target.id,
            amount=Decimal("5.00"),
            transaction_type=PointTransactionType.PACKET_CREATE,
            idempotency_key="frozen-user-debit",
        )
    with pytest.raises(AccountFrozenError):
        await pts.freeze_available_points(
            user_id=target.id,
            amount=Decimal("5.00"),
            transaction_type=PointTransactionType.SCHEDULED_PACKET_FREEZE,
            idempotency_key="frozen-user-freeze",
        )

    # Read-only queries still succeed for frozen user
    acct_summary = await pts.get_account_summary(target.id)
    assert acct_summary.available_balance == Decimal("25.00")

    unfrozen_detail = await user_svc.unfreeze_user(
        user_id=target.id,
        operator_id=admin.id,
        reason="排查完成",
    )
    assert unfrozen_detail.status == UserStatus.ACTIVE
    assert unfrozen_detail.frozen_reason is None


async def test_cross_bot_identity_rest_apis_and_bot_flows(phase3_env: Any) -> None:
    client, session_factory, bot_manager, sessions_by_token, headers = phase3_env

    # Seed super admin and register all 3 Bot roles
    async with session_factory() as s:
        admin_user = User(telegram_user_id=830001, first_name="MgmtAdmin", username="mgmt_admin")
        other_user = User(telegram_user_id=830999, first_name="BobBest", username="bob_best")
        s.add_all([admin_user, other_user])
        await s.flush()
        s.add_all(
            [
                AdminUser(user_id=admin_user.id, admin_role=AdminRole.SUPER_ADMIN.value),
                PointAccount(user_id=admin_user.id),
                PointAccount(user_id=other_user.id),
            ]
        )
        await s.commit()
        admin_id, other_user_id = admin_user.id, other_user.id

    op_headers = {**headers, "X-Operator-User-Id": str(admin_id)}

    mgmt_resp = await client.post(
        "/api/v1/bots",
        headers=op_headers,
        json={"bot_type": "MANAGEMENT", "token": P3_TOKENS["mgmt"], "auto_start": True},
    )
    user_bot_resp = await client.post(
        "/api/v1/bots",
        headers=op_headers,
        json={"bot_type": "USER_SERVICE", "token": P3_TOKENS["user"], "auto_start": True},
    )
    grp_bot_resp = await client.post(
        "/api/v1/bots",
        headers=op_headers,
        json={"bot_type": "GROUP_INTERACTION", "token": P3_TOKENS["grp1"], "auto_start": True},
    )
    assert mgmt_resp.status_code == 201
    assert user_bot_resp.status_code == 201
    assert grp_bot_resp.status_code == 201
    mgmt_bot_id = mgmt_resp.json()["id"]
    user_bot_id = user_bot_resp.json()["id"]
    grp_bot_id = grp_bot_resp.json()["id"]

    # Create and bind group
    grp_resp = await client.post(
        "/api/v1/groups",
        headers=op_headers,
        json={
            "telegram_chat_id": -100830011,
            "group_name": "P3 Group",
            "interaction_bot_id": grp_bot_id,
        },
    )
    assert grp_resp.status_code == 201
    group_id = grp_resp.json()["id"]

    # Grant POINT_GRANT & POINT_DEDUCT to admin via REST API
    assert (
        await client.put(
            "/api/v1/points/admin-permissions",
            headers=op_headers,
            json={
                "user_id": admin_id,
                "permission_code": "POINT_GRANT",
                "effect": "ALLOW",
            },
        )
    ).status_code == 200
    assert (
        await client.put(
            "/api/v1/points/admin-permissions",
            headers=op_headers,
            json={
                "user_id": admin_id,
                "permission_code": "POINT_DEDUCT",
                "effect": "ALLOW",
            },
        )
    ).status_code == 200

    # Group permission API
    gp_resp = await client.put(
        f"/api/v1/groups/{group_id}/permissions",
        headers=op_headers,
        json={
            "role_name": "USER",
            "permission_code": "PACKET_CREATE",
            "effect": "ALLOW",
        },
    )
    assert gp_resp.status_code == 200
    assert len(
        (await client.get(f"/api/v1/groups/{group_id}/permissions", headers=op_headers)).json()
    ) == 1

    # Fetch webhook secrets
    async with session_factory() as s:
        mgmt_wh = (await s.get(TelegramBot, mgmt_bot_id)).webhook_secret
        user_wh = (await s.get(TelegramBot, user_bot_id)).webhook_secret
        grp_wh = (await s.get(TelegramBot, grp_bot_id)).webhook_secret

    # 1. Cross-Bot unified identity: user sends /start to User Service Bot & Group Bot
    tg_uid = 830555
    assert (
        await client.post(
            f"/webhooks/telegram/{user_bot_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": user_wh},
            json={
                "update_id": 1,
                "message": {
                    "message_id": 1,
                    "date": 1735266000,
                    "chat": {"id": tg_uid, "type": "private"},
                    "from": {"id": tg_uid, "is_bot": False, "first_name": "Charlie"},
                    "text": "/start",
                    "entities": [{"offset": 0, "length": 6, "type": "bot_command"}],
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
                "message": {
                    "message_id": 2,
                    "date": 1735266001,
                    "chat": {"id": -100830011, "type": "supergroup", "title": "P3 Group"},
                    "from": {
                        "id": tg_uid,
                        "is_bot": False,
                        "first_name": "CharlieNew",
                        "username": "charlie_u",
                    },
                    "text": "/menu",
                    "entities": [{"offset": 0, "length": 5, "type": "bot_command"}],
                },
            },
        )
    ).status_code == 200

    # REST identify returns created=False and same internal user_id with 0.00 balance
    ident_resp = await client.post(
        "/api/v1/users/identify",
        headers=headers,
        json={"telegram_user_id": tg_uid, "first_name": "CharlieNew", "username": "charlie_u"},
    )
    assert ident_resp.status_code == 200
    assert ident_resp.json()["created"] is False
    target_user_id = ident_resp.json()["user"]["id"]
    assert ident_resp.json()["user"]["points"]["available_balance"] == "0.00"

    async with session_factory() as s:
        same_user_count = int(
            (
                await s.execute(
                    select(func.count(User.id)).where(User.telegram_user_id == tg_uid)
                )
            ).scalar_one()
        )
        assert same_user_count == 1
        service_logs = int(
            (
                await s.execute(
                    select(func.count(UserActivityLog.id)).where(
                        UserActivityLog.user_id == target_user_id,
                        UserActivityLog.activity_type == ActivityType.SERVICE_ACTIVE.value,
                    )
                )
            ).scalar_one()
        )
        assert service_logs >= 1

    # 2. Seed a red packet + gift round claim where OTHER user is best claimant to test masking
    async with session_factory() as s:
        staff = StaffMember(user_id=admin_id)
        s.add(staff)
        await s.flush()
        now = datetime.now(UTC)
        pkt = RedPacket(
            packet_no="PKT-P3-MASK",
            idempotency_key="pkt-p3-mask",
            group_id=group_id,
            bot_id=grp_bot_id,
            telegram_chat_id=-100830011,
            creator_user_id=admin_id,
            packet_type="NORMAL",
            funding_source_type="STAFF_FUND_ACCOUNT",
            funding_source_id=staff.id,
            total_points=Decimal("20.00"),
            total_count=2,
            claimed_points=Decimal("20.00"),
            claimed_count=2,
            status=PacketStatus.COMPLETED.value,
            config_snapshot={"version": 1},
            expires_at=now + timedelta(minutes=10),
        )
        s.add(pkt)
        await s.flush()
        rnd = GiftRound(
            round_no="RND-P3-MASK",
            packet_id=pkt.id,
            group_id=group_id,
            staff_id=staff.id,
            funding_source_type="STAFF_FUND_ACCOUNT",
            funding_source_id=staff.id,
            total_amount=Decimal("20.00"),
            round_status=RoundStatus.COMPLETED.value,
            next_round_status=NextRoundStatus.DECLINED.value,
            expires_at=now + timedelta(minutes=10),
        )
        s.add(rnd)
        await s.flush()
        other_claim = RedPacketClaim(
            packet_id=pkt.id,
            round_id=rnd.id,
            user_id=other_user_id,
            first_name_snapshot="BobOldName",
            claim_points=Decimal("12.50"),
            claim_status=ClaimStatus.RELEASED.value,
            idempotency_key="clm-p3-other",
        )
        my_claim = RedPacketClaim(
            packet_id=pkt.id,
            round_id=rnd.id,
            user_id=target_user_id,
            first_name_snapshot="CharlieNew",
            claim_points=Decimal("7.50"),
            claim_status=ClaimStatus.RELEASED.value,
            idempotency_key="clm-p3-me",
        )
        s.add_all([other_claim, my_claim])
        await s.flush()
        rnd.best_user_id = other_user_id
        rnd.best_claim_id = other_claim.id
        rnd.best_claim_points = Decimal("12.50")
        await s.commit()

    # 3. Grant & Deduct via REST API + User Service /me* queries (no leak of Bob's full TG ID)
    grant_api = await client.post(
        "/api/v1/points/grant",
        headers={**op_headers, "X-Idempotency-Key": "api-grant-1"},
        json={"user_id": target_user_id, "amount": "50.00", "reason": "API发放"},
    )
    assert grant_api.status_code == 200
    assert grant_api.json()["account"]["available_balance"] == "50.00"
    assert grant_api.json()["user_notified"] is True

    bad_scale_api = await client.post(
        "/api/v1/points/deduct",
        headers={**op_headers, "X-Idempotency-Key": "api-deduct-bad"},
        json={"user_id": target_user_id, "amount": "1.234", "reason": "小数超限"},
    )
    assert bad_scale_api.status_code == 400

    deduct_api = await client.post(
        "/api/v1/points/deduct",
        headers={**op_headers, "X-Idempotency-Key": "api-deduct-1"},
        json={"user_id": target_user_id, "amount": "10.25", "reason": "API扣除"},
    )
    assert deduct_api.status_code == 200
    assert deduct_api.json()["transaction"]["amount"] == "-10.25"
    assert deduct_api.json()["account"]["available_balance"] == "39.75"

    # Self-service read-only endpoints work even after freezing user
    assert (
        await client.post(
            f"/api/v1/users/{target_user_id}/freeze",
            headers=op_headers,
            json={"reason": "测试冻结"},
        )
    ).status_code == 200

    me_headers = {**headers, "X-Telegram-User-Id": str(tg_uid)}
    assert (await client.get("/api/v1/users/me", headers=me_headers)).status_code == 200
    me_pts = await client.get("/api/v1/users/me/points", headers=me_headers)
    assert me_pts.status_code == 200
    assert me_pts.json()["available_balance"] == "39.75"
    me_tx = await client.get("/api/v1/users/me/transactions?category=EXPENSE", headers=me_headers)
    assert me_tx.status_code == 200
    assert me_tx.json()["total"] == 1
    me_pkts = await client.get("/api/v1/users/me/packets?direction=CLAIMED", headers=me_headers)
    assert me_pkts.status_code == 200
    assert me_pkts.json()["claimed_total"] == 1
    me_rounds = await client.get("/api/v1/users/me/rounds", headers=me_headers)
    assert me_rounds.status_code == 200
    best_display = me_rounds.json()["items"][0]["best_user_display"]
    assert "*****9 · BobOldName" in best_display
    assert "830999" not in best_display

    # Unfreeze user via REST API
    assert (
        await client.post(
            f"/api/v1/users/{target_user_id}/unfreeze",
            headers=op_headers,
            json={"reason": "恢复正常"},
        )
    ).status_code == 200

    # 4. User Service Bot real callbacks
    for uid, data in enumerate(
        ["user:points", "user:tx:ALL:1", "user:packets:CLAIMED:1", "user:rounds:1", "user:profile"],
        start=10,
    ):
        resp = await client.post(
            f"/webhooks/telegram/{user_bot_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": user_wh},
            json={
                "update_id": uid,
                "callback_query": {
                    "id": f"u-cb-{uid}",
                    "from": {"id": tg_uid, "is_bot": False, "first_name": "CharlieNew"},
                    "chat_instance": "ci-u",
                    "data": data,
                    "message": {
                        "message_id": uid,
                        "date": 1735266010,
                        "chat": {"id": tg_uid, "type": "private"},
                        "text": "menu",
                    },
                },
            },
        )
        assert resp.status_code == 200

    user_bot_texts = [m.text for m in sessions_by_token[P3_TOKENS["user"]].sent_messages]
    assert any("可用积分：39.75" in t for t in user_bot_texts)
    assert any("*****9 · BobOldName" in t for t in user_bot_texts)
    assert all("830999" not in t for t in user_bot_texts)

    # 5. Management Bot 8-step deduct double-confirmation flow & duplicate confirmation click
    mgmt_sender = {"id": 830001, "is_bot": False, "first_name": "MgmtAdmin"}

    async def _send_mgmt_cb(upd_id: int, cb_data: str) -> None:
        r = await client.post(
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
                        "date": 1735266020,
                        "chat": {"id": 830001, "type": "private"},
                        "text": "admin",
                    },
                },
            },
        )
        assert r.status_code == 200

    async def _send_mgmt_msg(upd_id: int, text: str) -> None:
        r = await client.post(
            f"/webhooks/telegram/{mgmt_bot_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": mgmt_wh},
            json={
                "update_id": upd_id,
                "message": {
                    "message_id": upd_id,
                    "date": 1735266025,
                    "chat": {"id": 830001, "type": "private"},
                    "from": mgmt_sender,
                    "text": text,
                },
            },
        )
        assert r.status_code == 200

    await _send_mgmt_cb(100, f"mgmt:user:deduct:{target_user_id}")
    await _send_mgmt_msg(101, "9.75")
    await _send_mgmt_msg(102, "   ")  # Blank reason rejected, remains in waiting_reason
    await _send_mgmt_msg(103, "Bot二次确认扣除")

    mgmt_session = sessions_by_token[P3_TOKENS["mgmt"]]
    preview_msg = mgmt_session.sent_messages[-1]
    assert "扣除积分预览" in preview_msg.text
    markup_json = preview_msg.reply_markup.model_dump()  # type: ignore[union-attr]
    confirm_cb = markup_json["inline_keyboard"][0][0]["callback_data"]
    assert re.match(r"^mgmt:user:deduct_confirm:[0-9a-f]+$", confirm_cb)

    # First confirmation executes deduction
    await _send_mgmt_cb(104, confirm_cb)
    # Second confirmation click (duplicate) must NOT deduct again
    await _send_mgmt_cb(105, confirm_cb)

    final_pts = (
        await client.get(f"/api/v1/points/users/{target_user_id}", headers=op_headers)
    ).json()
    assert final_pts["available_balance"] == "30.00"
    assert final_pts["frozen_balance"] == "0.00"
    assert any("扣除原因不能为空" in m.text for m in mgmt_session.sent_messages)
    assert any("扣除积分成功" in m.text for m in mgmt_session.sent_messages)
