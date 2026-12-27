"""Integration tests for Phase 2 Bot management, group 1:1 binding, configs, and webhook API."""

from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import DeleteWebhook, SendMessage, SetWebhook, TelegramMethod
from aiogram.methods.base import TelegramType
from httpx import ASGITransport, AsyncClient
import pytest_asyncio
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.bots.manager import BotManager
from app.bots.telegram_client import TelegramBotIdentity
from app.config import Settings
from app.core.database import get_db_session
from app.core.exceptions import ValidationError
from app.core.security import TokenCipher, generate_encryption_key
from app.main import create_app
from app.models import AdminAuditLog, AdminUser, GiftRound, RedPacket, StaffMember, TelegramBot, User
from app.models.enums import AdminRole, BotRuntimeStatus, BotStatus, PacketStatus, RoundStatus


class FakeVerifier:
    """Deterministic Bot token verifier returning preconfigured identities."""

    def __init__(self, identities: dict[str, TelegramBotIdentity]) -> None:
        self._identities = identities

    async def verify_token(self, raw_token: str) -> TelegramBotIdentity:
        if raw_token not in self._identities:
            raise ValidationError("Invalid Telegram Bot token")
        return self._identities[raw_token]


class DummySession(BaseSession):
    """Minimal offline session for BotManager API integration tests."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,
    ) -> Any:
        self.calls.append(method)
        if isinstance(method, (SetWebhook, DeleteWebhook)):
            return True
        if isinstance(method, SendMessage):
            return {
                "message_id": len(self.calls),
                "date": 1735266000,
                "chat": {"id": method.chat_id, "type": "private" if method.chat_id > 0 else "supergroup"},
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


TOKENS = {
    "mgmt": "200001:AAFakeMgmt_00000000000000000000001",
    "mgmt2": "200099:AAFakeMgmt2_000000000000000000002",
    "user": "200002:AAFakeUser_00000000000000000000002",
    "grp1": "200011:AAFakeGrp1_00000000000000000000011",
    "grp2": "200012:AAFakeGrp2_00000000000000000000012",
    "grp3": "200013:AAFakeGrp3_00000000000000000000013",
}


@pytest_asyncio.fixture
async def phase2_env(
    settings: Settings,
    db_engine: AsyncEngine,
    redis_client: Redis,
) -> AsyncIterator[tuple[AsyncClient, async_sessionmaker[AsyncSession], BotManager, TokenCipher, dict[str, str]]]:
    cipher = TokenCipher(generate_encryption_key())
    verifier = FakeVerifier(
        {
            TOKENS["mgmt"]: TelegramBotIdentity(200001, "MgmtBot", "p2_mgmt_bot"),
            TOKENS["mgmt2"]: TelegramBotIdentity(200099, "MgmtBot2", "p2_mgmt2_bot"),
            TOKENS["user"]: TelegramBotIdentity(200002, "UserBot", "p2_user_bot"),
            TOKENS["grp1"]: TelegramBotIdentity(200011, "Grp1Bot", "p2_grp1_bot"),
            TOKENS["grp2"]: TelegramBotIdentity(200012, "Grp2Bot", "p2_grp2_bot"),
            TOKENS["grp3"]: TelegramBotIdentity(200013, "Grp3Bot", "p2_grp3_bot"),
        }
    )

    test_settings = settings.model_copy(
        update={
            "api_secret_key": "test-phase2-api-key",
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
            bot_factory=lambda token: Bot(token=token, session=DummySession()),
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

        headers = {"X-API-Key": "test-phase2-api-key"}
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            try:
                yield client, session_factory, bot_manager, cipher, headers
            finally:
                await bot_manager.shutdown_all()
                await outer_tx.rollback()


async def test_api_key_auth_required(phase2_env: Any) -> None:
    client, _, _, _, headers = phase2_env
    assert (await client.get("/api/v1/bots")).status_code == 401
    assert (await client.get("/api/v1/bots", headers={"X-API-Key": "bad"})).status_code == 401
    assert (await client.get("/api/v1/groups")).status_code == 401
    assert (await client.get("/api/v1/bots", headers=headers)).status_code == 200


async def test_register_bots_encryption_singleton_and_audit_redaction(phase2_env: Any) -> None:
    client, session_factory, _, cipher, headers = phase2_env

    # Invalid token rejected
    bad_resp = await client.post(
        "/api/v1/bots",
        headers=headers,
        json={"bot_type": "GROUP_INTERACTION", "token": "bad:token"},
    )
    assert bad_resp.status_code == 400

    # Register singleton management + user service Bots
    mgmt_resp = await client.post(
        "/api/v1/bots",
        headers=headers,
        json={"bot_type": "MANAGEMENT", "token": TOKENS["mgmt"]},
    )
    assert mgmt_resp.status_code == 201
    mgmt_body = mgmt_resp.json()
    assert "token" not in mgmt_body
    assert "encrypted_token" not in mgmt_body
    assert "webhook_secret" not in mgmt_body
    assert mgmt_body["runtime_status"] == BotRuntimeStatus.RUNNING.value

    # Second active MANAGEMENT Bot rejected (409)
    dup_mgmt = await client.post(
        "/api/v1/bots",
        headers=headers,
        json={"bot_type": "MANAGEMENT", "token": TOKENS["mgmt2"]},
    )
    assert dup_mgmt.status_code == 409

    user_resp = await client.post(
        "/api/v1/bots",
        headers=headers,
        json={"bot_type": "USER_SERVICE", "token": TOKENS["user"]},
    )
    assert user_resp.status_code == 201

    # Dynamically register 3 GROUP_INTERACTION Bots
    for key in ("grp1", "grp2", "grp3"):
        r = await client.post(
            "/api/v1/bots",
            headers=headers,
            json={"bot_type": "GROUP_INTERACTION", "token": TOKENS[key]},
        )
        assert r.status_code == 201
        assert r.json()["runtime_status"] == BotRuntimeStatus.RUNNING.value

    # Confirm DB stores encrypted token only and audit logs contain no plaintext token
    async with session_factory() as s:
        stored_mgmt = await s.get(TelegramBot, mgmt_body["id"])
        assert stored_mgmt is not None
        assert stored_mgmt.encrypted_token != TOKENS["mgmt"]
        assert TOKENS["mgmt"] not in stored_mgmt.encrypted_token
        assert cipher.decrypt(stored_mgmt.encrypted_token) == TOKENS["mgmt"]

        audits = list((await s.execute(select(AdminAuditLog))).scalars().all())
        assert len(audits) == 5
        for audit in audits:
            assert TOKENS["mgmt"] not in str(audit.after_data)
            assert "encrypted_token" not in str(audit.after_data)

    # /ready reports all 5 running Bots
    ready = await client.get("/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"]["bots"]["registered"] == 5
    assert ready.json()["checks"]["bots"]["running"] == 5


async def test_group_binding_config_and_safe_deactivation(phase2_env: Any) -> None:
    client, session_factory, bot_manager, _, headers = phase2_env

    # Create active admin for X-Operator-User-Id audit test
    async with session_factory() as s:
        admin = User(telegram_user_id=710001, first_name="SysAdmin")
        normal = User(telegram_user_id=710002, first_name="Regular")
        s.add_all([admin, normal])
        await s.flush()
        s.add(AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value))
        staff = StaffMember(user_id=admin.id)
        s.add(staff)
        await s.commit()
        admin_id, normal_id, staff_id = admin.id, normal.id, staff.id

    op_headers = {**headers, "X-Operator-User-Id": str(admin_id)}
    bad_op_headers = {**headers, "X-Operator-User-Id": str(normal_id)}
    assert (await client.get("/api/v1/bots", headers=bad_op_headers)).status_code == 200
    assert (
        await client.post(
            "/api/v1/groups",
            headers=bad_op_headers,
            json={"telegram_chat_id": -100555, "group_name": "Denied"},
        )
    ).status_code == 403

    # Register 1 USER_SERVICE and 2 GROUP_INTERACTION Bots
    user_bot_id = (
        await client.post(
            "/api/v1/bots",
            headers=op_headers,
            json={"bot_type": "USER_SERVICE", "token": TOKENS["user"]},
        )
    ).json()["id"]
    grp_bot_1_id = (
        await client.post(
            "/api/v1/bots",
            headers=op_headers,
            json={"bot_type": "GROUP_INTERACTION", "token": TOKENS["grp1"]},
        )
    ).json()["id"]
    grp_bot_2_id = (
        await client.post(
            "/api/v1/bots",
            headers=op_headers,
            json={"bot_type": "GROUP_INTERACTION", "token": TOKENS["grp2"]},
        )
    ).json()["id"]

    # Create two groups
    g1_id = (
        await client.post(
            "/api/v1/groups",
            headers=op_headers,
            json={"telegram_chat_id": -1007001, "group_name": "Group One"},
        )
    ).json()["id"]
    g2_id = (
        await client.post(
            "/api/v1/groups",
            headers=op_headers,
            json={"telegram_chat_id": -1007002, "group_name": "Group Two"},
        )
    ).json()["id"]

    # Cannot bind USER_SERVICE Bot to a group
    assert (
        await client.post(
            f"/api/v1/groups/{g1_id}/bind-bot",
            headers=op_headers,
            json={"interaction_bot_id": user_bot_id},
        )
    ).status_code == 400

    # Bind grp_bot_1 -> g1 succeeds
    bind1 = await client.post(
        f"/api/v1/groups/{g1_id}/bind-bot",
        headers=op_headers,
        json={"interaction_bot_id": grp_bot_1_id},
    )
    assert bind1.status_code == 200
    assert bind1.json()["interaction_bot_id"] == grp_bot_1_id

    # Cannot bind same grp_bot_1 -> g2
    assert (
        await client.post(
            f"/api/v1/groups/{g2_id}/bind-bot",
            headers=op_headers,
            json={"interaction_bot_id": grp_bot_1_id},
        )
    ).status_code == 409

    # Cannot overwrite g1 binding with grp_bot_2 without unbinding first
    assert (
        await client.post(
            f"/api/v1/groups/{g1_id}/bind-bot",
            headers=op_headers,
            json={"interaction_bot_id": grp_bot_2_id},
        )
    ).status_code == 409

    # Cannot deactivate Bot while still bound to active group
    assert (
        await client.delete(f"/api/v1/bots/{grp_bot_1_id}", headers=op_headers)
    ).status_code == 409

    # Add an ACTIVE red packet and unfinished gift round -> unbind and delete must fail (409)
    async with session_factory() as s:
        now = datetime.now(UTC)
        pkt = RedPacket(
            packet_no="PKT-P2-GUARD",
            idempotency_key="idem-p2-guard",
            group_id=g1_id,
            bot_id=grp_bot_1_id,
            telegram_chat_id=-1007001,
            creator_user_id=admin_id,
            packet_type="NORMAL",
            funding_source_type="STAFF_FUND_ACCOUNT",
            funding_source_id=staff_id,
            total_points=Decimal("10.00"),
            total_count=5,
            status=PacketStatus.ACTIVE.value,
            config_snapshot={"version": 1},
            expires_at=now + timedelta(minutes=10),
        )
        s.add(pkt)
        await s.flush()
        rnd = GiftRound(
            round_no="RND-P2-GUARD",
            packet_id=pkt.id,
            group_id=g1_id,
            staff_id=staff_id,
            funding_source_type="STAFF_FUND_ACCOUNT",
            funding_source_id=staff_id,
            total_amount=Decimal("10.00"),
            round_status=RoundStatus.ACTIVE.value,
            expires_at=now + timedelta(minutes=10),
        )
        s.add(rnd)
        await s.commit()
        pkt_id, rnd_id = pkt.id, rnd.id

    assert (
        await client.post(f"/api/v1/groups/{g1_id}/unbind-bot", headers=op_headers)
    ).status_code == 409

    # Complete packet & round -> unbind and deactivate succeed
    async with session_factory() as s:
        pkt = await s.get(RedPacket, pkt_id)
        rnd = await s.get(GiftRound, rnd_id)
        assert pkt is not None and rnd is not None
        pkt.status = PacketStatus.COMPLETED.value
        rnd.round_status = RoundStatus.COMPLETED.value
        await s.commit()

    unbind = await client.post(f"/api/v1/groups/{g1_id}/unbind-bot", headers=op_headers)
    assert unbind.status_code == 200
    assert unbind.json()["interaction_bot_id"] is None

    # Rebind grp_bot_1 -> g2 now succeeds!
    rebind = await client.post(
        f"/api/v1/groups/{g2_id}/bind-bot",
        headers=op_headers,
        json={"interaction_bot_id": grp_bot_1_id},
    )
    assert rebind.status_code == 200
    assert rebind.json()["interaction_bot_id"] == grp_bot_1_id

    # Deactivate unbound grp_bot_2 succeeds and stops runtime
    del_resp = await client.delete(f"/api/v1/bots/{grp_bot_2_id}", headers=op_headers)
    assert del_resp.status_code == 200
    assert del_resp.json()["status"] == BotStatus.INACTIVE.value
    assert del_resp.json()["runtime_status"] == BotRuntimeStatus.STOPPED.value
    assert not bot_manager.is_running(grp_bot_2_id)

    # Config update validates range, bumps config_version, and records audit snapshot
    cfg_bad = await client.patch(
        f"/api/v1/groups/{g1_id}/config",
        headers=op_headers,
        json={"min_packet_amount": "500.00"},
    )
    assert cfg_bad.status_code == 400

    cfg_ok = await client.patch(
        f"/api/v1/groups/{g1_id}/config",
        headers=op_headers,
        json={
            "min_packet_amount": "5.00",
            "max_packet_amount": "50.00",
            "default_expire_minutes": 15,
            "participation_balance_threshold": "10.00",
            "enable_gift_round": True,
        },
    )
    assert cfg_ok.status_code == 200
    cfg_body = cfg_ok.json()
    assert cfg_body["config_version"] == 2
    assert cfg_body["default_expire_minutes"] == 15
    assert cfg_body["enable_gift_round"] is True

    # Webhook endpoint validates X-Telegram-Bot-Api-Secret-Token and routes update
    async with session_factory() as s:
        stored_user_bot = await s.get(TelegramBot, user_bot_id)
        assert stored_user_bot is not None
        wh_secret = stored_user_bot.webhook_secret

    bad_wh = await client.post(
        f"/webhooks/telegram/{user_bot_id}",
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
        json={"update_id": 100},
    )
    assert bad_wh.status_code == 403

    ok_wh = await client.post(
        f"/webhooks/telegram/{user_bot_id}",
        headers={"X-Telegram-Bot-Api-Secret-Token": wh_secret},
        json={
            "update_id": 101,
            "message": {
                "message_id": 101,
                "date": 1735266000,
                "chat": {"id": 710002, "type": "private"},
                "from": {"id": 710002, "is_bot": False, "first_name": "Regular"},
                "text": "/start",
                "entities": [{"offset": 0, "length": 6, "type": "bot_command"}],
            },
        },
    )
    assert ok_wh.status_code == 200
    assert ok_wh.json() == {"ok": True}
