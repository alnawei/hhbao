"""Phase 8 end-to-end platform acceptance, security, compliance, and bootstrap tests."""

import ast
import re
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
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
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import and_, delete, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.api.deps import require_api_key
from app.bots.manager import BotManager
from app.bots.telegram_client import TelegramBotIdentity
from app.config import Settings
from app.core.database import create_session_factory
from app.core.exceptions import ValidationError
from app.core.security import TokenCipher, generate_encryption_key
from app.main import create_app
from app.models import (
    AdminAuditLog,
    AdminPermission,
    AdminUser,
    BotAssignment,
    GiftRound,
    GiftRoundEvent,
    GiftRoundResult,
    GroupBotConfig,
    GroupPermission,
    InvitationAttribution,
    InvitationLink,
    InvitationVisit,
    PointAccount,
    PointTransaction,
    RedPacket,
    RedPacketClaim,
    ScheduledTask,
    StaffFundAccount,
    StaffFundRecord,
    StaffMember,
    StaffRewardReview,
    StaffStatistic,
    SystemSetting,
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
    BotType,
    ClaimStatus,
    GroupPermissionCode,
    GroupRoleName,
    NextRoundStatus,
    PacketStatus,
    PacketType,
    PermissionEffect,
    PointTransactionType,
    RoundStatus,
    ScheduledTaskStatus,
    ScheduledTaskType,
    StaffFundRecordType,
)
from scripts.bootstrap_admin import bootstrap_admin

EXCLUDED_ROUTE_KEYWORDS = (
    "mine",
    "bomb",
    "jackpot",
    "rake",
    "gamble",
    "payout",
    "wager",
    "bet",
    "commission",
    "probability",
    "rigged",
    "fake_user",
    "cash_deposit",
    "cash_withdraw",
)


class _FakeVerifier:
    def __init__(self, identities: dict[str, TelegramBotIdentity]) -> None:
        self._identities = identities

    async def verify_token(self, raw_token: str) -> TelegramBotIdentity:
        if raw_token not in self._identities:
            raise ValidationError("Invalid Telegram Bot token")
        return self._identities[raw_token]


class _RecordingBotSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.sent_messages: list[SendMessage] = []

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,
    ) -> Any:
        if isinstance(method, (SetWebhook, DeleteWebhook, AnswerCallbackQuery, EditMessageText)):
            return True
        if isinstance(method, SendMessage):
            self.sent_messages.append(method)
            return Message.model_validate(
                {
                    "message_id": len(self.sent_messages),
                    "date": 1735266000,
                    "chat": {
                        "id": method.chat_id,
                        "type": "supergroup" if method.chat_id < 0 else "private",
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


def _api_headers(
    api_key: str,
    *,
    operator_id: int | None = None,
    telegram_user_id: int | None = None,
    idempotency_key: str | None = None,
) -> dict[str, str]:
    headers = {"X-API-Key": api_key}
    if operator_id is not None:
        headers["X-Operator-User-Id"] = str(operator_id)
    if telegram_user_id is not None:
        headers["X-Telegram-User-Id"] = str(telegram_user_id)
    if idempotency_key is not None:
        headers["X-Idempotency-Key"] = idempotency_key
    return headers


def _dependant_has_call(dependant: Any, target: Any) -> bool:
    if getattr(dependant, "call", None) is target:
        return True
    return any(_dependant_has_call(sub, target) for sub in getattr(dependant, "dependencies", []))


async def _cleanup_all_entities(
    sf: async_sessionmaker[AsyncSession],
    *,
    user_ids: list[int],
    staff_ids: list[int],
    bot_ids: list[int],
    group_ids: list[int],
) -> None:
    async with sf() as s:
        pkt_ids = (
            list(
                (await s.execute(select(RedPacket.id).where(RedPacket.group_id.in_(group_ids))))
                .scalars()
                .all()
            )
            if group_ids
            else []
        )
        rnd_ids = (
            list(
                (await s.execute(select(GiftRound.id).where(GiftRound.group_id.in_(group_ids))))
                .scalars()
                .all()
            )
            if group_ids
            else []
        )
        if rnd_ids:
            await s.execute(
                delete(ScheduledTask).where(
                    ScheduledTask.reference_id.in_(rnd_ids),
                    ScheduledTask.task_type.in_(
                        [
                            ScheduledTaskType.ROUND_EXPIRE.value,
                            ScheduledTaskType.NEXT_ROUND_OFFER_EXPIRE.value,
                            ScheduledTaskType.ROUND_RECOVERY.value,
                        ]
                    ),
                )
            )
            await s.execute(delete(GiftRoundResult).where(GiftRoundResult.round_id.in_(rnd_ids)))
            await s.execute(delete(GiftRoundEvent).where(GiftRoundEvent.round_id.in_(rnd_ids)))
            await s.execute(
                update(GiftRound)
                .where(GiftRound.id.in_(rnd_ids))
                .values(parent_round_id=None, next_round_id=None)
            )
        if pkt_ids:
            await s.execute(
                delete(ScheduledTask).where(
                    ScheduledTask.reference_id.in_(pkt_ids),
                    ScheduledTask.task_type.in_(
                        [
                            ScheduledTaskType.PACKET_SCHEDULED_PUBLISH.value,
                            ScheduledTaskType.PACKET_PUBLISH_RETRY.value,
                            ScheduledTaskType.PACKET_EXPIRE.value,
                        ]
                    ),
                )
            )
            await s.execute(delete(RedPacketClaim).where(RedPacketClaim.packet_id.in_(pkt_ids)))
        if rnd_ids:
            await s.execute(delete(GiftRound).where(GiftRound.id.in_(rnd_ids)))
        if pkt_ids:
            await s.execute(delete(RedPacket).where(RedPacket.id.in_(pkt_ids)))

        assign_ids: list[int] = []
        link_ids: list[int] = []
        fund_acc_ids: list[int] = []
        if staff_ids:
            assign_ids.extend(
                (
                    await s.execute(
                        select(BotAssignment.id).where(BotAssignment.staff_id.in_(staff_ids))
                    )
                )
                .scalars()
                .all()
            )
            fund_acc_ids.extend(
                (
                    await s.execute(
                        select(StaffFundAccount.id).where(StaffFundAccount.staff_id.in_(staff_ids))
                    )
                )
                .scalars()
                .all()
            )
            link_ids.extend(
                (
                    await s.execute(
                        select(InvitationLink.id).where(InvitationLink.staff_id.in_(staff_ids))
                    )
                )
                .scalars()
                .all()
            )
        if bot_ids:
            assign_ids.extend(
                (
                    await s.execute(
                        select(BotAssignment.id).where(BotAssignment.bot_id.in_(bot_ids))
                    )
                )
                .scalars()
                .all()
            )
            link_ids.extend(
                (
                    await s.execute(
                        select(InvitationLink.id).where(InvitationLink.bot_id.in_(bot_ids))
                    )
                )
                .scalars()
                .all()
            )
        if group_ids:
            link_ids.extend(
                (
                    await s.execute(
                        select(InvitationLink.id).where(InvitationLink.group_id.in_(group_ids))
                    )
                )
                .scalars()
                .all()
            )
        assign_ids = list(set(assign_ids))
        link_ids = list(set(link_ids))

        attr_ids: list[int] = []
        if link_ids:
            attr_ids.extend(
                (
                    await s.execute(
                        select(InvitationAttribution.id).where(
                            InvitationAttribution.source_invite_id.in_(link_ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            await s.execute(
                delete(InvitationVisit).where(InvitationVisit.invite_link_id.in_(link_ids))
            )
            await s.execute(
                delete(InvitationAttribution).where(
                    InvitationAttribution.source_invite_id.in_(link_ids)
                )
            )
        if user_ids:
            attr_ids.extend(
                (
                    await s.execute(
                        select(InvitationAttribution.id).where(
                            InvitationAttribution.user_id.in_(user_ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            await s.execute(
                delete(InvitationAttribution).where(InvitationAttribution.user_id.in_(user_ids))
            )
        attr_ids = list(set(attr_ids))
        if staff_ids:
            await s.execute(delete(InvitationVisit).where(InvitationVisit.staff_id.in_(staff_ids)))
            await s.execute(delete(StaffStatistic).where(StaffStatistic.staff_id.in_(staff_ids)))
            await s.execute(
                delete(StaffRewardReview).where(StaffRewardReview.staff_id.in_(staff_ids))
            )
        if group_ids:
            await s.execute(delete(InvitationVisit).where(InvitationVisit.group_id.in_(group_ids)))
            await s.execute(delete(StaffStatistic).where(StaffStatistic.group_id.in_(group_ids)))
        if link_ids:
            await s.execute(delete(InvitationLink).where(InvitationLink.id.in_(link_ids)))
        if assign_ids:
            await s.execute(delete(BotAssignment).where(BotAssignment.id.in_(assign_ids)))
        if staff_ids:
            await s.execute(delete(StaffFundRecord).where(StaffFundRecord.staff_id.in_(staff_ids)))
            await s.execute(delete(StaffFundAccount).where(StaffFundAccount.staff_id.in_(staff_ids)))
            await s.execute(delete(StaffMember).where(StaffMember.id.in_(staff_ids)))
        if group_ids:
            await s.execute(delete(GroupPermission).where(GroupPermission.group_id.in_(group_ids)))
            await s.execute(delete(GroupBotConfig).where(GroupBotConfig.group_id.in_(group_ids)))
            await s.execute(delete(TelegramGroup).where(TelegramGroup.id.in_(group_ids)))
        if bot_ids:
            await s.execute(delete(TelegramBot).where(TelegramBot.id.in_(bot_ids)))

        admin_user_ids = (
            list(
                (await s.execute(select(AdminUser.id).where(AdminUser.user_id.in_(user_ids))))
                .scalars()
                .all()
            )
            if user_ids
            else []
        )
        audit_clauses = [
            and_(AdminAuditLog.target_type == "system", AdminAuditLog.target_id == "recovery_sweep")
        ]
        if user_ids:
            audit_clauses.append(AdminAuditLog.operator_id.in_(user_ids))
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "user",
                    AdminAuditLog.target_id.in_([str(i) for i in user_ids]),
                )
            )
        if admin_user_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "admin_user",
                    AdminAuditLog.target_id.in_([str(i) for i in admin_user_ids]),
                )
            )
        if bot_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "telegram_bot",
                    AdminAuditLog.target_id.in_([str(i) for i in bot_ids]),
                )
            )
        if group_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type.in_(
                        ["telegram_group", "group_bot_config", "group_permission"]
                    ),
                    AdminAuditLog.target_id.in_([str(i) for i in group_ids]),
                )
            )
        if staff_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "staff_member",
                    AdminAuditLog.target_id.in_([str(i) for i in staff_ids]),
                )
            )
        if fund_acc_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "staff_fund_account",
                    AdminAuditLog.target_id.in_([str(i) for i in fund_acc_ids]),
                )
            )
        if assign_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "bot_assignment",
                    AdminAuditLog.target_id.in_([str(i) for i in assign_ids]),
                )
            )
        if link_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "invitation_link",
                    AdminAuditLog.target_id.in_([str(i) for i in link_ids]),
                )
            )
        if attr_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "invitation_attribution",
                    AdminAuditLog.target_id.in_([str(i) for i in attr_ids]),
                )
            )
        if pkt_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "red_packet",
                    AdminAuditLog.target_id.in_([str(i) for i in pkt_ids]),
                )
            )
        if rnd_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "gift_round",
                    AdminAuditLog.target_id.in_([str(i) for i in rnd_ids]),
                )
            )
        await s.execute(delete(AdminAuditLog).where(or_(*audit_clauses)))

        if user_ids:
            await s.execute(delete(UserActivityLog).where(UserActivityLog.user_id.in_(user_ids)))
            await s.execute(delete(AdminPermission).where(AdminPermission.user_id.in_(user_ids)))
            await s.execute(delete(AdminUser).where(AdminUser.user_id.in_(user_ids)))
            await s.execute(delete(PointTransaction).where(PointTransaction.user_id.in_(user_ids)))
            await s.execute(delete(PointAccount).where(PointAccount.user_id.in_(user_ids)))
            await s.execute(delete(User).where(User.id.in_(user_ids)))

        await s.execute(
            text(
                "INSERT INTO system_settings (setting_key, setting_value, description, updated_by) "
                "VALUES ('max_assistants_per_bot', '{\"value\": 5}'::jsonb, "
                "'Default maximum active assistant staff per group interaction Bot', NULL) "
                "ON CONFLICT (setting_key) DO UPDATE "
                "SET setting_value = '{\"value\": 5}'::jsonb, updated_by = NULL"
            )
        )
        await s.commit()


@pytest.mark.asyncio
async def test_full_e2e_multi_bot_multi_group_lifecycle_and_reconciliation(
    settings: Settings,
    db_engine: AsyncEngine,
    redis_client: Redis,
) -> None:
    """Exercise all 3 Bot roles, multi-group isolation, rounds, invites, recovery, and reconciliation."""
    sf = create_session_factory(db_engine)
    enc_key = generate_encryption_key()
    cipher = TokenCipher(enc_key)
    api_key = "p8-e2e-strong-api-secret-key"
    test_settings = settings.model_copy(
        update={
            "api_secret_key": api_key,
            "token_encryption_key": enc_key,
            "webhook_base_url": "https://example.com",
        }
    )

    tokens = {
        "mgmt": "810001:AAphase8MgmtBotToken00000000000001",
        "user": "810002:AAphase8UserBotToken00000000000002",
        "grp_a": "810003:AAphase8GrpABotToken00000000000003",
        "grp_b": "810004:AAphase8GrpBBotToken00000000000004",
    }
    verifier = _FakeVerifier(
        {
            tokens["mgmt"]: TelegramBotIdentity(810001, "p8_mgmt_bot", "P8Mgmt"),
            tokens["user"]: TelegramBotIdentity(810002, "p8_user_bot", "P8User"),
            tokens["grp_a"]: TelegramBotIdentity(810003, "p8_grp_a_bot", "P8GrpA"),
            tokens["grp_b"]: TelegramBotIdentity(810004, "p8_grp_b_bot", "P8GrpB"),
        }
    )
    rec_session = _RecordingBotSession()
    bot_manager = BotManager(
        session_factory=sf,
        token_cipher=cipher,
        redis_client=redis_client,
        run_mode="webhook",
        webhook_base_url="https://example.com",
        bot_factory=lambda tok: Bot(token=tok, session=rec_session),
        token_verifier=verifier,
    )

    app = create_app(test_settings)
    app.state.settings = test_settings
    app.state.db_engine = db_engine
    app.state.session_factory = sf
    app.state.redis_client = redis_client
    app.state.token_cipher = cipher
    app.state.token_verifier = verifier
    app.state.bot_manager = bot_manager

    user_ids: list[int] = []
    staff_ids: list[int] = []
    bot_ids: list[int] = []
    group_ids: list[int] = []

    try:
        # 1. Bootstrap super admin via production CLI helper
        async with sf() as s:
            boot = await bootstrap_admin(
                s,
                telegram_user_id=98000001,
                first_name="验收超管",
                username="p8_superadmin",
                role=AdminRole.SUPER_ADMIN,
                grant_point_permissions=True,
            )
            admin_id = boot["user_id"]
            user_ids.append(admin_id)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            admin_hdr = _api_headers(api_key, operator_id=admin_id)

            # 2. Register 1 MANAGEMENT + 1 USER_SERVICE + 2 GROUP_INTERACTION Bots
            for key, btype in (
                ("mgmt", BotType.MANAGEMENT.value),
                ("user", BotType.USER_SERVICE.value),
                ("grp_a", BotType.GROUP_INTERACTION.value),
                ("grp_b", BotType.GROUP_INTERACTION.value),
            ):
                rb = await client.post(
                    "/api/v1/bots",
                    headers=admin_hdr,
                    json={"bot_type": btype, "token": tokens[key], "auto_start": True},
                )
                assert rb.status_code == 201, rb.text
                bot_ids.append(rb.json()["id"])
            _mgmt_bot_id, _user_bot_id, bot_a_id, bot_b_id = bot_ids

            # Create Group A (gift round enabled, threshold=0) & Group B (threshold=500, welfare enabled)
            ga = await client.post(
                "/api/v1/groups",
                headers=admin_hdr,
                json={"telegram_chat_id": -100980001, "group_name": "验收群A", "interaction_bot_id": bot_a_id},
            )
            gb = await client.post(
                "/api/v1/groups",
                headers=admin_hdr,
                json={"telegram_chat_id": -100980002, "group_name": "验收群B", "interaction_bot_id": bot_b_id},
            )
            assert ga.status_code == 201 and gb.status_code == 201
            grp_a_id, grp_b_id = ga.json()["id"], gb.json()["id"]
            group_ids.extend([grp_a_id, grp_b_id])

            cfg_a = await client.patch(
                f"/api/v1/groups/{grp_a_id}/config",
                headers=admin_hdr,
                json={
                    "enable_normal_packet": True,
                    "enable_welfare_packet": True,
                    "enable_gift_round": True,
                    "participation_balance_threshold": "0.00",
                    "min_packet_amount": "1.00",
                    "max_packet_amount": "500.00",
                },
            )
            cfg_b = await client.patch(
                f"/api/v1/groups/{grp_b_id}/config",
                headers=admin_hdr,
                json={
                    "enable_normal_packet": True,
                    "enable_welfare_packet": True,
                    "enable_gift_round": False,
                    "participation_balance_threshold": "500.00",
                    "min_packet_amount": "1.00",
                    "max_packet_amount": "500.00",
                },
            )
            assert cfg_a.status_code == 200 and cfg_b.status_code == 200

            # Configure group_permissions (sole authority)
            for gid, role, perm_code in (
                (grp_a_id, GroupRoleName.STAFF.value, GroupPermissionCode.PACKET_CREATE.value),
                (grp_a_id, GroupRoleName.USER.value, GroupPermissionCode.PACKET_CREATE.value),
                (grp_b_id, GroupRoleName.ADMIN.value, GroupPermissionCode.WELFARE_PACKET_CREATE.value),
            ):
                rp = await client.put(
                    f"/api/v1/groups/{gid}/permissions",
                    headers=admin_hdr,
                    json={"role_name": role, "permission_code": perm_code, "effect": PermissionEffect.ALLOW.value},
                )
                assert rp.status_code == 200, rp.text

            # Identify users (staff_a, staff_b, u1 without username, u2, u3)
            async def _identify(tg_id: int, first_name: str, username: str | None = None, bot_id: int | None = None, group_id: int | None = None) -> int:
                ri = await client.post(
                    "/api/v1/users/identify",
                    headers=_api_headers(api_key),
                    json={
                        "telegram_user_id": tg_id,
                        "first_name": first_name,
                        "username": username,
                        "bot_id": bot_id,
                        "group_id": group_id,
                        "action_name": "e2e_identify",
                    },
                )
                assert ri.status_code == 200, ri.text
                uid = ri.json()["user"]["id"]
                if uid not in user_ids:
                    user_ids.append(uid)
                return uid

            staff_a_uid = await _identify(98000011, "员工甲", "p8_staff_a", bot_a_id, grp_a_id)
            staff_b_uid = await _identify(98000012, "员工乙", "p8_staff_b", bot_b_id, grp_b_id)
            u1_tg, u2_tg, u3_tg = 98000021, 98000022, 98000023
            u1_uid = await _identify(u1_tg, "张三", None, bot_a_id, grp_a_id)
            u2_uid = await _identify(u2_tg, "李四", "p8_u2", bot_a_id, grp_a_id)
            u3_uid = await _identify(u3_tg, "王五", None, bot_b_id, grp_b_id)

            # Confirm unified identity across User Service Bot
            r_me = await client.get(
                "/api/v1/users/me",
                headers=_api_headers(api_key, telegram_user_id=u1_tg),
            )
            assert r_me.status_code == 200 and r_me.json()["id"] == u1_uid

            # 3. Staff A & B + PRIMARY assignments + fund allocation + invitation first-touch lock
            rsa = await client.post("/api/v1/staff", headers=admin_hdr, json={"user_id": staff_a_uid})
            rsb = await client.post("/api/v1/staff", headers=admin_hdr, json={"user_id": staff_b_uid})
            assert rsa.status_code == 201 and rsb.status_code == 201
            staff_a_id, staff_b_id = rsa.json()["id"], rsb.json()["id"]
            staff_ids.extend([staff_a_id, staff_b_id])

            for bid, sid in ((bot_a_id, staff_a_id), (bot_b_id, staff_b_id)):
                ra = await client.post(
                    "/api/v1/staff/assignments",
                    headers=admin_hdr,
                    json={"bot_id": bid, "staff_id": sid, "assignment_role": AssignmentRole.PRIMARY.value},
                )
                assert ra.status_code == 201, ra.text

            for sid, key in ((staff_a_id, "p8-fund-a"), (staff_b_id, "p8-fund-b")):
                rf = await client.post(
                    f"/api/v1/staff/{sid}/fund-account/allocate",
                    headers=_api_headers(api_key, operator_id=admin_id, idempotency_key=key),
                    json={"amount": "300.00", "reason": "验收初始礼包资金"},
                )
                assert rf.status_code == 200, rf.text

            link_a = await client.post(
                "/api/v1/invitations",
                headers=admin_hdr,
                json={"staff_id": staff_a_id, "bot_id": bot_a_id, "group_id": grp_a_id},
            )
            link_b = await client.post(
                "/api/v1/invitations",
                headers=admin_hdr,
                json={"staff_id": staff_b_id, "bot_id": bot_b_id, "group_id": grp_b_id},
            )
            assert link_a.status_code == 201 and link_b.status_code == 201
            code_a, code_b = link_a.json()["invite_code"], link_b.json()["invite_code"]

            # First-touch attribution immutable check using fresh invitee tg IDs
            inv1_tg, inv2_tg = 98000031, 98000032
            v1 = await client.post(
                "/api/v1/invitations/visits",
                headers=_api_headers(api_key),
                json={"invite_code": code_a, "telegram_user_id": inv1_tg, "first_name": "新客一"},
            )
            assert v1.status_code == 201 and v1.json()["attributed_staff_id"] == staff_a_id
            user_ids.append(v1.json()["user_id"])

            v1_re = await client.post(
                "/api/v1/invitations/visits",
                headers=_api_headers(api_key),
                json={"invite_code": code_b, "telegram_user_id": inv1_tg, "first_name": "新客一"},
            )
            assert v1_re.status_code == 201
            assert v1_re.json()["is_new_attribution"] is False
            assert v1_re.json()["attributed_staff_id"] == staff_a_id

            v2 = await client.post(
                "/api/v1/invitations/visits",
                headers=_api_headers(api_key),
                json={"invite_code": code_b, "telegram_user_id": inv2_tg, "first_name": "新客二"},
            )
            assert v2.status_code == 201 and v2.json()["attributed_staff_id"] == staff_b_id
            user_ids.append(v2.json()["user_id"])

            # 4. Point grant / deduct idempotency & audit link
            g_admin = await client.post(
                "/api/v1/points/grant",
                headers=_api_headers(api_key, operator_id=admin_id, idempotency_key="p8-grant-adm"),
                json={"user_id": admin_id, "amount": "200.00", "reason": "福利发放准备"},
            )
            assert g_admin.status_code == 200, g_admin.text

            g_u1 = await client.post(
                "/api/v1/points/grant",
                headers=_api_headers(api_key, operator_id=admin_id, idempotency_key="p8-grant-u1"),
                json={"user_id": u1_uid, "amount": "80.00", "reason": "测试发放"},
            )
            d_u1 = await client.post(
                "/api/v1/points/deduct",
                headers=_api_headers(api_key, operator_id=admin_id, idempotency_key="p8-deduct-u1"),
                json={"user_id": u1_uid, "amount": "10.00", "reason": "验收扣除核验"},
            )
            d_u1_dup = await client.post(
                "/api/v1/points/deduct",
                headers=_api_headers(api_key, operator_id=admin_id, idempotency_key="p8-deduct-u1"),
                json={"user_id": u1_uid, "amount": "10.00", "reason": "验收扣除核验"},
            )
            assert g_u1.status_code == 200 and d_u1.status_code == 200 and d_u1_dup.status_code == 200
            assert d_u1_dup.json()["is_duplicate"] is True
            assert d_u1.json()["transaction"]["id"] == d_u1_dup.json()["transaction"]["id"]
            assert Decimal(d_u1.json()["account"]["available_balance"]) == Decimal("70.00")
            assert d_u1.json()["audit_log_id"] is not None

            # Verify u1 cannot enter Round 1 using frozen points (available=40 + frozen=30 = 70 >= 60)
            sch_u1 = await client.post(
                "/api/v1/packets",
                headers=_api_headers(api_key, telegram_user_id=u1_tg, idempotency_key="p8-u1-freeze"),
                json={
                    "group_id": grp_a_id,
                    "packet_type": PacketType.NORMAL.value,
                    "total_points": "30",
                    "total_count": 2,
                    "scheduled_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                    "auto_publish": False,
                },
            )
            assert sch_u1.status_code == 201, sch_u1.text
            sch_u1_pkt_id = sch_u1.json()["id"]

            # 5. Group A Gift Round 1 (staff funded, 60.00 / 2 shares)
            rp1 = await client.post(
                "/api/v1/packets",
                headers=_api_headers(api_key, telegram_user_id=98000011, idempotency_key="p8-r1-create"),
                json={
                    "group_id": grp_a_id,
                    "packet_type": PacketType.NORMAL.value,
                    "total_points": "60.00",
                    "total_count": 2,
                    "expire_minutes": 10,
                    "auto_publish": True,
                },
            )
            assert rp1.status_code == 201, rp1.text
            pkt1_id = rp1.json()["id"]

            # Rejected because available=40 < 60 even though available+frozen=70 >= 60
            c_fail = await client.post(
                f"/api/v1/packets/{pkt1_id}/claims",
                headers=_api_headers(api_key, telegram_user_id=u1_tg, idempotency_key="p8-r1-u1-fail"),
            )
            assert c_fail.status_code == 400, c_fail.text

            # Cancel scheduled freeze -> available=70, then top up u1, u2, u3 to >= 100
            cancel_sch = await client.post(
                f"/api/v1/packets/{sch_u1_pkt_id}/cancel",
                headers=_api_headers(api_key, telegram_user_id=u1_tg),
            )
            assert cancel_sch.status_code == 200
            for uid, amt, key in (
                (u1_uid, "30.00", "p8-top-u1"),
                (u2_uid, "100.00", "p8-top-u2"),
                (u3_uid, "100.00", "p8-top-u3"),
            ):
                rg = await client.post(
                    "/api/v1/points/grant",
                    headers=_api_headers(api_key, operator_id=admin_id, idempotency_key=key),
                    json={"user_id": uid, "amount": amt, "reason": "参与资格充值"},
                )
                assert rg.status_code == 200

            # Both claim Round 1 -> auto BEST_LOCKED -> SUCCESS + OFFERED
            c1 = await client.post(
                f"/api/v1/packets/{pkt1_id}/claims",
                headers=_api_headers(api_key, telegram_user_id=u1_tg, idempotency_key="p8-r1-u1-ok"),
            )
            c2 = await client.post(
                f"/api/v1/packets/{pkt1_id}/claims",
                headers=_api_headers(api_key, telegram_user_id=u2_tg, idempotency_key="p8-r1-u2-ok"),
            )
            assert c1.status_code == 200 and c2.status_code == 200, (c1.text, c2.text)

            r_list = await client.get(f"/api/v1/rounds?group_id={grp_a_id}", headers=admin_hdr)
            # Group A has 2 rounds so far: cancelled sch_u1 scheduled packet round + active Round 1
            assert r_list.status_code == 200 and r_list.json()["total"] == 2
            r1 = next(i for i in r_list.json()["items"] if i["packet_id"] == pkt1_id)
            r1_id = r1["id"]
            assert r1["round_status"] == RoundStatus.SUCCESS.value
            assert r1["next_round_status"] == NextRoundStatus.OFFERED.value

            best_uid = r1["best_user_id"]
            best_tg = u1_tg if best_uid == u1_uid else u2_tg
            other_tg = u2_tg if best_uid == u1_uid else u1_tg

            # Snapshot immutability & zero raw Telegram ID leak
            async with sf() as s:
                u1_row = await s.get(User, u1_uid)
                assert u1_row is not None
                u1_row.first_name = "改名后的张三"
                await s.commit()

            claims_resp = await client.get(
                f"/api/v1/packets/{pkt1_id}/claims", headers=admin_hdr
            )
            assert claims_resp.status_code == 200
            u1_claim = next(
                i for i in claims_resp.json()["items"] if i["claim_id"] == c1.json()["claim_id"]
            )
            assert u1_claim["first_name_snapshot"] == "张三"
            assert str(u1_tg) not in u1_claim["public_user_display"]
            assert u1_claim["public_user_display"].endswith("· 张三")

            best_resp = await client.get(
                f"/api/v1/rounds/{r1_id}/best-candidate", headers=admin_hdr
            )
            assert best_resp.status_code == 200
            assert str(best_tg) not in best_resp.json()["display_text"]

            # Non-best user rejected; tampered amount rejected
            non_best_conf = await client.post(
                f"/api/v1/rounds/{r1_id}/next-round/confirm",
                headers=_api_headers(api_key, telegram_user_id=other_tg, idempotency_key="p8-r2-bad-user"),
                json={"total_amount": "60.00", "total_count": 2},
            )
            assert non_best_conf.status_code == 403

            tamper_conf = await client.post(
                f"/api/v1/rounds/{r1_id}/next-round/confirm",
                headers=_api_headers(api_key, telegram_user_id=best_tg, idempotency_key="p8-r2-tamper"),
                json={"total_amount": "50.00", "total_count": 2},
            )
            assert tamper_conf.status_code == 400

            # Best user confirms Round 2 -> Round 1 COMPLETED/CREATED
            r2_conf = await client.post(
                f"/api/v1/rounds/{r1_id}/next-round/confirm",
                headers=_api_headers(api_key, telegram_user_id=best_tg, idempotency_key="p8-r2-ok"),
                json={"total_amount": "60.00", "total_count": 2},
            )
            assert r2_conf.status_code == 200, r2_conf.text
            assert r2_conf.json()["parent_round"]["round_status"] == RoundStatus.COMPLETED.value
            assert r2_conf.json()["parent_round"]["next_round_status"] == NextRoundStatus.CREATED.value
            r2_id = r2_conf.json()["next_round"]["id"]
            pkt2_id = r2_conf.json()["packet"]["id"]

            # One claim on Round 2, then test /expire auth guard + real expiry refunds
            c_r2 = await client.post(
                f"/api/v1/packets/{pkt2_id}/claims",
                headers=_api_headers(api_key, telegram_user_id=u3_tg, idempotency_key="p8-r2-u3-claim"),
            )
            assert c_r2.status_code == 200, c_r2.text
            u3_r2_pts = Decimal(c_r2.json()["claim_points"])

            # Phase 8 hardening: missing operator header on /expire must return 401
            exp_no_auth = await client.post(
                f"/api/v1/rounds/{r2_id}/expire", headers=_api_headers(api_key)
            )
            assert exp_no_auth.status_code == 401

            # Non-admin operator header must return 403
            exp_bad_auth = await client.post(
                f"/api/v1/rounds/{r2_id}/expire",
                headers=_api_headers(api_key, operator_id=u1_uid),
            )
            assert exp_bad_auth.status_code == 403

            async with sf() as s:
                past = datetime.now(UTC) - timedelta(minutes=2)
                await s.execute(
                    update(GiftRound).where(GiftRound.id == r2_id).values(expires_at=past)
                )
                await s.execute(
                    update(RedPacket).where(RedPacket.id == pkt2_id).values(expires_at=past)
                )
                await s.commit()

            exp_ok = await client.post(f"/api/v1/rounds/{r2_id}/expire", headers=admin_hdr)
            assert exp_ok.status_code == 200, exp_ok.text
            assert exp_ok.json()["round_status"] == RoundStatus.REFUNDED.value
            assert Decimal(exp_ok.json()["refunded_claims_points"]) == u3_r2_pts
            assert Decimal(exp_ok.json()["unclaimed_returned_points"]) == Decimal("60.00") - u3_r2_pts

            # Verify u3 got frozen points refunded to own available_balance; unclaimed went to staff A fund
            async with sf() as s:
                u3_acct = (
                    await s.execute(select(PointAccount).where(PointAccount.user_id == u3_uid))
                ).scalar_one()
                assert u3_acct.available_balance == Decimal("100.00") + u3_r2_pts
                assert u3_acct.frozen_balance == Decimal("0.00")
                ret_rec = (
                    await s.execute(
                        select(StaffFundRecord).where(
                            StaffFundRecord.staff_id == staff_a_id,
                            StaffFundRecord.record_type == StaffFundRecordType.ROUND_UNCLAIMED_RETURN.value,
                            StaffFundRecord.reference_id == r2_id,
                        )
                    )
                ).scalar_one()
                assert ret_rec.amount == Decimal("60.00") - u3_r2_pts

            # 6. Group B welfare packet (exempt from threshold=500, direct RELEASED) + stale task recovery
            wb = await client.post(
                "/api/v1/packets",
                headers=_api_headers(api_key, operator_id=admin_id, idempotency_key="p8-gb-welfare"),
                json={
                    "group_id": grp_b_id,
                    "packet_type": PacketType.WELFARE.value,
                    "total_points": "20.00",
                    "total_count": 2,
                    "auto_publish": True,
                },
            )
            assert wb.status_code == 201, wb.text
            wb_claim = await client.post(
                f"/api/v1/packets/{wb.json()['id']}/claims",
                headers=_api_headers(api_key, telegram_user_id=u3_tg, idempotency_key="p8-gb-w-u3"),
            )
            assert wb_claim.status_code == 200
            assert wb_claim.json()["claim_status"] == ClaimStatus.RELEASED.value

            sch_wb = await client.post(
                "/api/v1/packets",
                headers=_api_headers(api_key, operator_id=admin_id, idempotency_key="p8-gb-sch-welfare"),
                json={
                    "group_id": grp_b_id,
                    "packet_type": PacketType.WELFARE.value,
                    "total_points": "10.00",
                    "total_count": 1,
                    "scheduled_at": (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
                    "auto_publish": False,
                },
            )
            assert sch_wb.status_code == 201, sch_wb.text
            sch_wb_id = sch_wb.json()["id"]
            async with sf() as s:
                past = datetime.now(UTC) - timedelta(minutes=5)
                await s.execute(
                    update(ScheduledTask)
                    .where(
                        ScheduledTask.task_type == ScheduledTaskType.PACKET_SCHEDULED_PUBLISH.value,
                        ScheduledTask.reference_id == sch_wb_id,
                    )
                    .values(
                        task_status=ScheduledTaskStatus.RUNNING.value,
                        scheduled_at=past,
                        locked_by="crashed-worker",
                        locked_at=past,
                    )
                )
                s.add(
                    UserActivityLog(
                        user_id=u1_uid,
                        bot_id=_user_bot_id,
                        group_id=None,
                        activity_type=ActivityType.SERVICE_ACTIVE.value,
                        action_name="me_query",
                    )
                )
                await s.commit()

            rec_run = await client.post("/api/v1/admin/tasks/recover", headers=admin_hdr)
            assert rec_run.status_code == 200, rec_run.text
            async with sf() as s:
                recovered_pkt = await s.get(RedPacket, sch_wb_id)
                assert recovered_pkt is not None and recovered_pkt.status == PacketStatus.ACTIVE.value

            # 7. Cross-group & privilege isolation checks
            staff_a_hdr = _api_headers(api_key, telegram_user_id=98000011)
            for forbidden_path in (
                f"/api/v1/staff/{staff_b_id}/fund-account",
                f"/api/v1/staff/{staff_b_id}/statistics",
                f"/api/v1/invitations?group_id={grp_b_id}",
                f"/api/v1/invitations/attributions?group_id={grp_b_id}",
            ):
                resp = await client.get(forbidden_path, headers=staff_a_hdr)
                assert resp.status_code == 403, f"{forbidden_path} returned {resp.status_code}: {resp.text}"

            for admin_path in (
                "/api/v1/statistics/overview",
                "/api/v1/audit-logs",
                "/api/v1/admin/settings",
            ):
                r_no_op = await client.get(admin_path, headers=_api_headers(api_key))
                assert r_no_op.status_code == 401
                r_user = await client.get(admin_path, headers=_api_headers(api_key, operator_id=u1_uid))
                assert r_user.status_code == 403

            # 8. Global reconciliation & overview statistics
            r_rec = await client.get("/api/v1/statistics/reconciliation", headers=admin_hdr)
            assert r_rec.status_code == 200, r_rec.text
            assert r_rec.json()["is_consistent"] is True, r_rec.json()
            assert r_rec.json()["issues"] == []

            r_ov = await client.get("/api/v1/statistics/overview", headers=admin_hdr)
            assert r_ov.status_code == 200, r_ov.text
            ov = r_ov.json()
            assert ov["users"]["interaction_active_users"] >= 1
            assert ov["users"]["service_active_users"] >= 1
            assert ov["groups"]["total_groups"] == 2
            assert ov["rounds"]["total_rounds"] == 3
    finally:
        await bot_manager.shutdown_all()
        await _cleanup_all_entities(
            sf,
            user_ids=user_ids,
            staff_ids=staff_ids,
            bot_ids=bot_ids,
            group_ids=group_ids,
        )


def test_codebase_excluded_features_and_security_audit() -> None:
    """Verify zero excluded keywords in OpenAPI, zero float() in app/, API key guards, and prod Settings."""
    app = create_app(Settings(_env_file=None))
    spec = app.openapi()
    assert spec["info"]["version"] == "1.0.0"

    # 1. Excluded keywords check across all routes & operationIds
    for path, methods in spec["paths"].items():
        for method_info in methods.values():
            tokens_to_check = [path.lower(), str(method_info.get("operationId", "")).lower()]
            for candidate in tokens_to_check:
                for kw in EXCLUDED_ROUTE_KEYWORDS:
                    assert not re.search(rf"(?:^|[/_\-]){re.escape(kw)}(?:$|[/_\-])", candidate), (
                        f"Excluded keyword '{kw}' found in route {path}"
                    )

    # 2. Zero float() calls in app/
    app_root = Path(__file__).resolve().parents[2] / "app"
    for py_file in app_root.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "float":
                raise AssertionError(f"Forbidden float() call in {py_file}:{node.lineno}")

    # 3. Every /api/v1/* route must enforce require_api_key (traverse FastAPI _IncludedRouter wrappers)
    def _collect_routes(routes: list[Any]) -> list[Any]:
        collected: list[Any] = []
        for r in routes:
            if hasattr(r, "original_router"):
                collected.extend(_collect_routes(r.original_router.routes))
            else:
                collected.append(r)
        return collected

    checked = 0
    for route in _collect_routes(app.routes):
        if isinstance(route, APIRoute) and route.path.startswith("/api/v1/"):
            checked += 1
            assert _dependant_has_call(route.dependant, require_api_key), (
                f"Route {route.path} missing require_api_key dependency"
            )
    assert checked >= 80

    # 4. Production settings guards
    valid_fernet = generate_encryption_key()
    with pytest.raises(ValueError, match="api_secret_key"):
        Settings(
            _env_file=None,
            app_env="production",
            api_secret_key="short",
            token_encryption_key=valid_fernet,
        )
    with pytest.raises(ValueError, match="api_secret_key"):
        Settings(
            _env_file=None,
            app_env="production",
            api_secret_key="CHANGE_ME_1234567890",
            token_encryption_key=valid_fernet,
        )
    with pytest.raises(Exception):
        Settings(
            _env_file=None,
            app_env="production",
            api_secret_key="a-very-strong-production-secret-key",
            token_encryption_key="not-a-valid-fernet-key",
        )
    with pytest.raises(ValueError, match="https://"):
        Settings(
            _env_file=None,
            app_env="production",
            api_secret_key="a-very-strong-production-secret-key",
            token_encryption_key=valid_fernet,
            bot_run_mode="webhook",
            webhook_base_url="http://insecure.example.com",
        )
    ok_prod = Settings(
        _env_file=None,
        app_env="production",
        api_secret_key="a-very-strong-production-secret-key",
        token_encryption_key=valid_fernet,
        bot_run_mode="webhook",
        webhook_base_url="https://bot.example.com",
    )
    assert ok_prod.app_env == "production"


@pytest.mark.asyncio
async def test_bootstrap_admin_script_idempotent(db_engine: AsyncEngine) -> None:
    """Verify bootstrap_admin creates SUPER_ADMIN once and updates idempotently on re-run."""
    sf = create_session_factory(db_engine)
    user_ids: list[int] = []
    try:
        async with sf() as s:
            r1 = await bootstrap_admin(
                s,
                telegram_user_id=98999901,
                first_name="初始超管",
                username="@boot_admin",
                role=AdminRole.SUPER_ADMIN,
                grant_point_permissions=True,
            )
            user_ids.append(r1["user_id"])
            assert r1["created_user"] is True
            assert r1["created_admin"] is True
            assert set(r1["point_permissions_granted"]) == {
                AdminPermissionCode.POINT_GRANT.value,
                AdminPermissionCode.POINT_DEDUCT.value,
            }

            r2 = await bootstrap_admin(
                s,
                telegram_user_id=98999901,
                first_name="更新超管",
                username="boot_admin_v2",
                role=AdminRole.ADMIN,
                grant_point_permissions=True,
            )
            assert r2["user_id"] == r1["user_id"]
            assert r2["admin_user_id"] == r1["admin_user_id"]
            assert r2["created_user"] is False
            assert r2["created_admin"] is False
            assert r2["admin_role"] == AdminRole.ADMIN.value

            logs = list(
                (
                    await s.execute(
                        select(AdminAuditLog).where(
                            AdminAuditLog.action_type == "ADMIN_BOOTSTRAP",
                            AdminAuditLog.target_id == str(r1["admin_user_id"]),
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(logs) == 2
    finally:
        await _cleanup_all_entities(sf, user_ids=user_ids, staff_ids=[], bot_ids=[], group_ids=[])
