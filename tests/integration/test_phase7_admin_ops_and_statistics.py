"""Integration tests for Phase 7: statistics, ledger reconciliation, anomaly alerts, task recovery, audit logs, system settings, REST API, and Management Bot."""

from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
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
from sqlalchemy import and_, delete, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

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
    BotRuntimeStatus,
    BotType,
    GroupPermissionCode,
    GroupRoleName,
    PacketStatus,
    PacketType,
    PermissionEffect,
    RoundStatus,
    ScheduledTaskStatus,
    ScheduledTaskType,
    UserStatus,
)
from app.services.claim_service import ClaimService
from app.services.invitation_service import InvitationService
from app.services.packet_service import PacketService
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.round_service import RoundService
from app.services.staff_fund_service import StaffFundService
from app.services.staff_service import StaffService
from app.services.task_recovery_service import TaskRecoveryService


class FakeVerifier:
    def __init__(self, identities: dict[str, TelegramBotIdentity]) -> None:
        self._identities = identities

    async def verify_token(self, raw_token: str) -> TelegramBotIdentity:
        if raw_token not in self._identities:
            raise ValidationError("Invalid Telegram Bot token")
        return self._identities[raw_token]


class NoopPublisher:
    async def send_group_packet_message(self, **_: object) -> int:
        return 7701

    async def edit_group_packet_message(self, **_: object) -> bool:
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


async def _clear_alert_dedup_keys(redis_client: Redis) -> None:
    keys = [k async for k in redis_client.scan_iter(match="hhbao:alert_sent:*")]
    if keys:
        await redis_client.delete(*keys)


async def _cleanup_phase7(
    sf: async_sessionmaker[AsyncSession],
    *,
    group_ids: list[int],
    bot_ids: list[int],
    user_ids: list[int],
    staff_ids: list[int],
    extra_setting_keys: list[str],
    tg_chat_ids: list[int] | None = None,
    tg_user_ids: list[int] | None = None,
) -> None:
    async with sf() as s:
        if tg_chat_ids:
            extra_gids = list(
                (
                    await s.execute(
                        select(TelegramGroup.id).where(TelegramGroup.telegram_chat_id.in_(tg_chat_ids))
                    )
                )
                .scalars()
                .all()
            )
            group_ids = list({*group_ids, *extra_gids})
        if tg_user_ids:
            extra_uids = list(
                (await s.execute(select(User.id).where(User.telegram_user_id.in_(tg_user_ids))))
                .scalars()
                .all()
            )
            user_ids = list({*user_ids, *extra_uids})
        if user_ids:
            extra_sids = list(
                (await s.execute(select(StaffMember.id).where(StaffMember.user_id.in_(user_ids))))
                .scalars()
                .all()
            )
            staff_ids = list({*staff_ids, *extra_sids})

        pkt_ids: list[int] = []
        rnd_ids: list[int] = []
        task_ids: list[int] = []
        link_ids: list[int] = []
        fund_acc_ids: list[int] = []
        assign_ids: list[int] = []
        review_ids: list[int] = []
        attr_ids: list[int] = []

        if group_ids:
            pkt_ids = list(
                (await s.execute(select(RedPacket.id).where(RedPacket.group_id.in_(group_ids))))
                .scalars()
                .all()
            )
            rnd_ids = list(
                (await s.execute(select(GiftRound.id).where(GiftRound.group_id.in_(group_ids))))
                .scalars()
                .all()
            )
            link_ids.extend(
                (
                    await s.execute(
                        select(InvitationLink.id).where(InvitationLink.group_id.in_(group_ids))
                    )
                )
                .scalars()
                .all()
            )
            if rnd_ids:
                tids = list(
                    (
                        await s.execute(
                            select(ScheduledTask.id).where(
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
                    )
                    .scalars()
                    .all()
                )
                task_ids.extend(tids)
                await s.execute(delete(ScheduledTask).where(ScheduledTask.id.in_(tids))) if tids else None
                await s.execute(delete(GiftRoundResult).where(GiftRoundResult.round_id.in_(rnd_ids)))
                await s.execute(delete(GiftRoundEvent).where(GiftRoundEvent.round_id.in_(rnd_ids)))
                await s.execute(
                    update(GiftRound)
                    .where(GiftRound.id.in_(rnd_ids))
                    .values(parent_round_id=None, next_round_id=None)
                )
            if pkt_ids:
                tids = list(
                    (
                        await s.execute(
                            select(ScheduledTask.id).where(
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
                    )
                    .scalars()
                    .all()
                )
                task_ids.extend(tids)
                await s.execute(delete(ScheduledTask).where(ScheduledTask.id.in_(tids))) if tids else None
                await s.execute(delete(RedPacketClaim).where(RedPacketClaim.packet_id.in_(pkt_ids)))
            if rnd_ids:
                await s.execute(delete(GiftRound).where(GiftRound.id.in_(rnd_ids)))
            if pkt_ids:
                await s.execute(delete(RedPacket).where(RedPacket.id.in_(pkt_ids)))

        # Also clean any synthetic standalone test tasks (ref=999999)
        synth_tids = list(
            (
                await s.execute(
                    select(ScheduledTask.id).where(ScheduledTask.idempotency_key.like("p7_%"))
                )
            )
            .scalars()
            .all()
        )
        if synth_tids:
            task_ids.extend(synth_tids)
            await s.execute(delete(ScheduledTask).where(ScheduledTask.id.in_(synth_tids)))

        if staff_ids:
            fund_acc_ids = list(
                (
                    await s.execute(
                        select(StaffFundAccount.id).where(StaffFundAccount.staff_id.in_(staff_ids))
                    )
                )
                .scalars()
                .all()
            )
            assign_ids = list(
                (
                    await s.execute(
                        select(BotAssignment.id).where(BotAssignment.staff_id.in_(staff_ids))
                    )
                )
                .scalars()
                .all()
            )
            review_ids = list(
                (
                    await s.execute(
                        select(StaffRewardReview.id).where(StaffRewardReview.staff_id.in_(staff_ids))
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
            assign_ids = list(
                {
                    *assign_ids,
                    *(
                        (
                            await s.execute(
                                select(BotAssignment.id).where(BotAssignment.bot_id.in_(bot_ids))
                            )
                        )
                        .scalars()
                        .all()
                    ),
                }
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
        link_ids = list(set(link_ids))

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

        audit_clauses = [
            and_(
                AdminAuditLog.target_type == "system",
                AdminAuditLog.target_id == "recovery_sweep",
            ),
            and_(
                AdminAuditLog.target_type == "system_setting",
                AdminAuditLog.target_id.in_(["max_assistants_per_bot", *extra_setting_keys]),
            ),
        ]
        if user_ids:
            audit_clauses.append(AdminAuditLog.operator_id.in_(user_ids))
        if group_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type.in_(
                        ["telegram_group", "group_bot_config", "group_permission"]
                    ),
                    AdminAuditLog.target_id.in_([str(i) for i in group_ids]),
                )
            )
        if bot_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "telegram_bot",
                    AdminAuditLog.target_id.in_([str(i) for i in bot_ids]),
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
        if review_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "staff_reward_review",
                    AdminAuditLog.target_id.in_([str(i) for i in review_ids]),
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
                    AdminAuditLog.target_id.in_([str(i) for i in set(attr_ids)]),
                )
            )
        if task_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "scheduled_task",
                    AdminAuditLog.target_id.in_([str(i) for i in set(task_ids)]),
                )
            )
        await s.execute(delete(AdminAuditLog).where(or_(*audit_clauses)))

        if extra_setting_keys:
            await s.execute(
                delete(SystemSetting).where(SystemSetting.setting_key.in_(extra_setting_keys))
            )
        await s.execute(
            text(
                "INSERT INTO system_settings (setting_key, setting_value, updated_by) "
                "VALUES ('max_assistants_per_bot', '{\"value\": 5}'::jsonb, NULL) "
                "ON CONFLICT (setting_key) DO UPDATE "
                "SET setting_value = '{\"value\": 5}'::jsonb, updated_by = NULL"
            )
        )

        if user_ids:
            await s.execute(delete(UserActivityLog).where(UserActivityLog.user_id.in_(user_ids)))
            await s.execute(delete(AdminPermission).where(AdminPermission.user_id.in_(user_ids)))
            await s.execute(delete(AdminUser).where(AdminUser.user_id.in_(user_ids)))
            await s.execute(delete(PointTransaction).where(PointTransaction.user_id.in_(user_ids)))
            await s.execute(delete(PointAccount).where(PointAccount.user_id.in_(user_ids)))
            await s.execute(delete(User).where(User.id.in_(user_ids)))
        await s.commit()


@pytest_asyncio.fixture
async def phase7_env(
    settings: Settings,
    db_engine: AsyncEngine,
    redis_client: Redis,
) -> AsyncIterator[dict[str, Any]]:
    sf = create_session_factory(db_engine)
    enc_key = generate_encryption_key()
    cipher = TokenCipher(enc_key)
    test_settings = settings.model_copy(
        update={
            "api_secret_key": "p7-test-api-key",
            "token_encryption_key": enc_key,
            "webhook_base_url": "https://example.com",
        }
    )

    mgmt_tok = "710001:AAphase7MgmtBotToken00000000000001"
    b1_tok = "710002:AAphase7GrpBotOneToken000000000001"
    verifier = FakeVerifier(
        {
            mgmt_tok: TelegramBotIdentity(710001, "p7_mgmt_bot", "P7Mgmt"),
            b1_tok: TelegramBotIdentity(710002, "p7_grp1_bot", "P7Grp1"),
        }
    )

    rec_session = RecordingBotSession()
    bot_manager = BotManager(
        session_factory=sf,
        token_cipher=cipher,
        redis_client=redis_client,
        run_mode="webhook",
        webhook_base_url="https://example.com",
        bot_factory=lambda tok: Bot(token=tok, session=rec_session),
        token_verifier=verifier,
    )
    recovery_service = TaskRecoveryService(
        session_factory=sf,
        publisher=bot_manager,
        offer_notifier=bot_manager,
    )

    app = create_app(test_settings)
    app.state.settings = test_settings
    app.state.db_engine = db_engine
    app.state.session_factory = sf
    app.state.redis_client = redis_client
    app.state.token_cipher = cipher
    app.state.token_verifier = verifier
    app.state.bot_manager = bot_manager
    app.state.task_recovery_service = recovery_service

    user_ids: list[int] = []
    bot_ids: list[int] = []
    group_ids: list[int] = []
    staff_ids: list[int] = []
    extra_setting_keys: list[str] = ["p7_test_setting"]
    tg_user_ids: list[int] = [9800001, 9800002, 9800003, 9800004, 9800005, 9800091]
    tg_chat_ids: list[int] = [-100980001]

    await _clear_alert_dedup_keys(redis_client)
    await _cleanup_phase7(
        sf,
        group_ids=[],
        bot_ids=[],
        user_ids=[],
        staff_ids=[],
        extra_setting_keys=extra_setting_keys,
        tg_chat_ids=tg_chat_ids,
        tg_user_ids=tg_user_ids,
    )

    async with sf() as s:
        admin_u = User(telegram_user_id=9800001, username="p7_admin", first_name="管理员")
        staff_u = User(telegram_user_id=9800002, username="p7_staff", first_name="员工")
        u1 = User(telegram_user_id=9800003, username="p7_u1", first_name="张三")
        u2 = User(telegram_user_id=9800004, username="p7_u2", first_name="李四")
        frozen_u = User(
            telegram_user_id=9800005,
            username="p7_frozen",
            first_name="冻结户",
            status=UserStatus.FROZEN.value,
            frozen_reason="测试冻结",
        )
        s.add_all([admin_u, staff_u, u1, u2, frozen_u])
        await s.flush()
        for u in [admin_u, staff_u, u1, u2, frozen_u]:
            s.add(PointAccount(user_id=u.id))
            user_ids.append(u.id)
        s.add(AdminUser(user_id=admin_u.id, admin_role=AdminRole.SUPER_ADMIN.value))

        mgmt_bot = TelegramBot(
            bot_type=BotType.MANAGEMENT.value,
            bot_username="p7_mgmt_bot",
            bot_name="P7Mgmt",
            telegram_bot_id=710001,
            encrypted_token=cipher.encrypt(mgmt_tok),
            webhook_secret="p7-mgmt-secret",
        )
        bot1 = TelegramBot(
            bot_type=BotType.GROUP_INTERACTION.value,
            bot_username="p7_grp1_bot",
            bot_name="P7Grp1",
            telegram_bot_id=710002,
            encrypted_token=cipher.encrypt(b1_tok),
            webhook_secret="p7-b1-secret",
        )
        s.add_all([mgmt_bot, bot1])
        await s.flush()
        bot_ids.extend([mgmt_bot.id, bot1.id])

        grp1 = TelegramGroup(
            telegram_chat_id=-100980001,
            group_name="Phase7 运营群",
            interaction_bot_id=bot1.id,
        )
        s.add(grp1)
        await s.flush()
        group_ids.append(grp1.id)
        s.add(
            GroupBotConfig(
                group_id=grp1.id,
                enable_normal_packet=True,
                enable_welfare_packet=True,
                enable_gift_round=True,
                participation_balance_threshold=Decimal("0.00"),
                min_packet_amount=Decimal("1.00"),
                max_packet_amount=Decimal("1000.00"),
                default_packet_count=2,
                min_packet_count=1,
                max_packet_count=20,
                default_expire_minutes=10,
            )
        )
        await s.commit()

        admin_id = admin_u.id
        staff_uid = staff_u.id
        u1_id = u1.id
        u2_id = u2.id
        mgmt_bot_id = mgmt_bot.id
        bot1_id = bot1.id
        grp1_id = grp1.id
        bot_records = [mgmt_bot, bot1]

    async with sf() as s:
        perm = PermissionService(s)
        await perm.set_admin_permission(
            permission_code=AdminPermissionCode.POINT_GRANT,
            effect=PermissionEffect.ALLOW,
            user_id=admin_id,
            operator_id=admin_id,
        )
        await perm.set_admin_permission(
            permission_code=AdminPermissionCode.POINT_DEDUCT,
            effect=PermissionEffect.ALLOW,
            user_id=admin_id,
            operator_id=admin_id,
        )
        for role, pcode in [
            (GroupRoleName.ADMIN, GroupPermissionCode.WELFARE_PACKET_CREATE),
            (GroupRoleName.ADMIN, GroupPermissionCode.PACKET_CREATE),
            (GroupRoleName.ADMIN, GroupPermissionCode.ROUND_MANAGE),
            (GroupRoleName.STAFF, GroupPermissionCode.PACKET_CREATE),
        ]:
            await perm.set_group_permission(
                group_id=grp1_id,
                role_name=role,
                permission_code=pcode,
                effect=PermissionEffect.ALLOW,
                operator_id=admin_id,
            )
        st = await StaffService(s).add_staff(operator_id=admin_id, user_id=staff_uid)
        staff_ids.append(st.id)
        await StaffService(s).assign_bot_staff(
            bot_id=bot1_id,
            staff_id=st.id,
            assignment_role=AssignmentRole.PRIMARY,
            operator_id=admin_id,
        )
        await StaffFundService(s).allocate_funds(
            staff_id=st.id,
            amount="500.00",
            operator_id=admin_id,
            reason="初始运营资金",
            idempotency_key="p7_init_staff_fund",
        )
        ps = PointService(s)
        await ps.admin_grant_points(
            operator_id=admin_id,
            user_id=admin_id,
            amount="1000.00",
            reason="管理员福利资金",
            idempotency_key="p7_init_admin_pts",
        )
        await ps.admin_grant_points(
            operator_id=admin_id,
            user_id=u1_id,
            amount="200.00",
            reason="用户1测试积分",
            idempotency_key="p7_init_u1_pts",
        )
        await ps.admin_grant_points(
            operator_id=admin_id,
            user_id=u2_id,
            amount="200.00",
            reason="用户2测试积分",
            idempotency_key="p7_init_u2_pts",
        )
        staff_id = st.id

    for rec in bot_records:
        await bot_manager.register_and_start_bot(rec)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        try:
            yield {
                "sf": sf,
                "redis": redis_client,
                "client": client,
                "api_key": "p7-test-api-key",
                "bot_manager": bot_manager,
                "recovery_service": recovery_service,
                "rec_session": rec_session,
                "admin_id": admin_id,
                "staff_id": staff_id,
                "staff_uid": staff_uid,
                "u1_id": u1_id,
                "u2_id": u2_id,
                "mgmt_bot_id": mgmt_bot_id,
                "bot1_id": bot1_id,
                "grp1_id": grp1_id,
                "user_ids": user_ids,
                "bot_ids": bot_ids,
                "group_ids": group_ids,
                "staff_ids": staff_ids,
                "extra_setting_keys": extra_setting_keys,
                "tg_user_ids": tg_user_ids,
                "tg_chat_ids": tg_chat_ids,
            }
        finally:
            await bot_manager.shutdown_all()
            await _clear_alert_dedup_keys(redis_client)
            await _cleanup_phase7(
                sf,
                group_ids=group_ids,
                bot_ids=bot_ids,
                user_ids=user_ids,
                staff_ids=staff_ids,
                extra_setting_keys=extra_setting_keys,
                tg_chat_ids=tg_chat_ids,
                tg_user_ids=tg_user_ids,
            )


def _headers(api_key: str, *, operator_id: int | None = None) -> dict[str, str]:
    h = {"X-API-Key": api_key}
    if operator_id is not None:
        h["X-Operator-User-Id"] = str(operator_id)
    return h


@pytest.mark.asyncio
async def test_statistics_reconciliation_and_alerts_with_dedup(phase7_env: dict[str, Any]) -> None:
    sf = phase7_env["sf"]
    client: AsyncClient = phase7_env["client"]
    api_key = phase7_env["api_key"]
    admin_id = phase7_env["admin_id"]
    staff_id = phase7_env["staff_id"]
    staff_uid = phase7_env["staff_uid"]
    u1_id = phase7_env["u1_id"]
    u2_id = phase7_env["u2_id"]
    bot1_id = phase7_env["bot1_id"]
    grp1_id = phase7_env["grp1_id"]
    rec_session: RecordingBotSession = phase7_env["rec_session"]

    async with sf() as s:
        pkt_svc = PacketService(s, publisher=NoopPublisher())
        claim_svc = ClaimService(s, publisher=NoopPublisher(), offer_notifier=None)
        inv_svc = InvitationService(s)
        link = await inv_svc.get_or_create_primary_link(
            staff_id=staff_id, bot_id=bot1_id, group_id=grp1_id, actor_user_id=admin_id
        )
        await inv_svc.record_visit(
            invite_code=link.invite_code,
            telegram_user_id=9800091,
            first_name="新访客",
            bot_id=bot1_id,
        )
        # Immediate welfare packet claimed by u1
        wp = await pkt_svc.create_packet(
            creator_user_id=admin_id,
            group_id=grp1_id,
            packet_type=PacketType.WELFARE,
            total_points="20.00",
            total_count=2,
            idempotency_key="p7_welfare_imm",
            auto_publish=True,
        )
        await claim_svc.claim_packet(
            packet_id=wp.id, claimer_user_id=u1_id, idempotency_key="p7_wp_claim_u1"
        )
        # Gift round packet created by staff, claimed by u1 and u2 -> auto locks & completes settlement
        rp = await pkt_svc.create_packet(
            creator_user_id=staff_uid,
            group_id=grp1_id,
            packet_type=PacketType.NORMAL,
            total_points="100.00",
            total_count=2,
            idempotency_key="p7_round_pkt",
            bot_id=bot1_id,
            auto_publish=True,
        )
        await claim_svc.claim_packet(
            packet_id=rp.id, claimer_user_id=u1_id, idempotency_key="p7_rp_claim_u1"
        )
        await claim_svc.claim_packet(
            packet_id=rp.id, claimer_user_id=u2_id, idempotency_key="p7_rp_claim_u2"
        )
        s.add(
            UserActivityLog(
                user_id=u1_id,
                bot_id=None,
                group_id=None,
                activity_type=ActivityType.SERVICE_ACTIVE.value,
                action_name="balance_query",
            )
        )
        await s.commit()

    # Check overview & welfare stats & clean reconciliation
    r_ov = await client.get(
        "/api/v1/statistics/overview", headers=_headers(api_key, operator_id=admin_id)
    )
    assert r_ov.status_code == 200
    ov = r_ov.json()
    assert ov["users"]["total_users"] == 6
    assert ov["users"]["frozen_users"] == 1
    assert ov["users"]["interaction_active_users"] >= 2
    assert ov["users"]["service_active_users"] == 1
    assert ov["packets"]["welfare_packets"] == 1
    assert ov["packets"]["normal_packets"] == 1
    assert ov["staff"]["total_invite_visits"] == 1
    assert ov["staff"]["total_attributed_users"] == 1

    r_ws = await client.get(
        "/api/v1/statistics/welfare", headers=_headers(api_key, operator_id=admin_id)
    )
    assert r_ws.status_code == 200
    assert Decimal(r_ws.json()["total_points"]) == Decimal("20.00")
    assert r_ws.json()["claims_count"] == 1

    r_rec = await client.get(
        "/api/v1/statistics/reconciliation", headers=_headers(api_key, operator_id=admin_id)
    )
    assert r_rec.status_code == 200
    assert r_rec.json()["is_consistent"] is True
    assert r_rec.json()["issues"] == []

    # Simulate anomalies: SQL tamper, ERROR bot, FAILED task, stale RUNNING task
    async with sf() as s:
        await s.execute(
            update(PointAccount)
            .where(PointAccount.user_id == u1_id)
            .values(available_balance=PointAccount.available_balance + Decimal("1.00"))
        )
        await s.execute(
            update(TelegramBot)
            .where(TelegramBot.id == bot1_id)
            .values(runtime_status=BotRuntimeStatus.ERROR.value, last_error="Simulated crash")
        )
        s.add_all(
            [
                ScheduledTask(
                    task_type=ScheduledTaskType.PACKET_EXPIRE.value,
                    reference_id=999999,
                    idempotency_key="p7_alert_failed_task",
                    payload={},
                    scheduled_at=datetime.now(UTC) - timedelta(minutes=5),
                    task_status=ScheduledTaskStatus.FAILED.value,
                    last_error="boom",
                ),
                ScheduledTask(
                    task_type=ScheduledTaskType.PACKET_EXPIRE.value,
                    reference_id=999999,
                    idempotency_key="p7_alert_stale_task",
                    payload={},
                    scheduled_at=datetime.now(UTC) - timedelta(minutes=10),
                    task_status=ScheduledTaskStatus.RUNNING.value,
                    locked_by="dead-worker",
                    locked_at=datetime.now(UTC) - timedelta(minutes=10),
                ),
            ]
        )
        await s.commit()

    try:
        r_alerts = await client.get(
            "/api/v1/admin/alerts", headers=_headers(api_key, operator_id=admin_id)
        )
        assert r_alerts.status_code == 200
        codes = set(r_alerts.json()["counts_by_code"].keys())
        assert {"LEDGER_MISMATCH", "BOT_RUNTIME_ERROR", "TASK_FAILED", "TASK_STALE_LEASE"} <= codes

        # Dispatch notifies admin once, immediate second call is deduped by Redis
        rec_session.sent_messages.clear()
        r_n1 = await client.post(
            "/api/v1/admin/alerts/notify", headers=_headers(api_key, operator_id=admin_id)
        )
        assert r_n1.status_code == 200
        assert r_n1.json()["new_alerts_dispatched"] >= 4
        assert r_n1.json()["admins_notified"] == 1
        assert any("平台异常告警" in m.text for m in rec_session.sent_messages)

        r_n2 = await client.post(
            "/api/v1/admin/alerts/notify", headers=_headers(api_key, operator_id=admin_id)
        )
        assert r_n2.status_code == 200
        assert r_n2.json()["new_alerts_dispatched"] == 0
        assert r_n2.json()["skipped_dedup"] >= 4
    finally:
        # Restore tampered balance & bot status
        async with sf() as s:
            await s.execute(
                update(PointAccount)
                .where(PointAccount.user_id == u1_id)
                .values(available_balance=PointAccount.available_balance - Decimal("1.00"))
            )
            await s.execute(
                update(TelegramBot)
                .where(TelegramBot.id == bot1_id)
                .values(runtime_status=BotRuntimeStatus.RUNNING.value, last_error=None)
            )
            await s.commit()


@pytest.mark.asyncio
async def test_task_crash_recovery_stranded_states_and_manual_retry(phase7_env: dict[str, Any]) -> None:
    sf = phase7_env["sf"]
    client: AsyncClient = phase7_env["client"]
    api_key = phase7_env["api_key"]
    admin_id = phase7_env["admin_id"]
    staff_uid = phase7_env["staff_uid"]
    u1_id = phase7_env["u1_id"]
    bot1_id = phase7_env["bot1_id"]
    grp1_id = phase7_env["grp1_id"]

    now = datetime.now(UTC)
    async with sf() as s:
        pkt_svc = PacketService(s, publisher=NoopPublisher())
        claim_svc = ClaimService(s, publisher=NoopPublisher(), offer_notifier=None)

        # 1. Scheduled welfare packet with stale RUNNING task
        sch_wp = await pkt_svc.create_packet(
            creator_user_id=admin_id,
            group_id=grp1_id,
            packet_type=PacketType.WELFARE,
            total_points="30.00",
            total_count=2,
            scheduled_at=now + timedelta(minutes=10),
            idempotency_key="p7_rec_sch_wp",
            auto_publish=False,
        )
        await s.execute(
            update(ScheduledTask)
            .where(
                ScheduledTask.task_type == ScheduledTaskType.PACKET_SCHEDULED_PUBLISH.value,
                ScheduledTask.reference_id == sch_wp.id,
            )
            .values(
                task_status=ScheduledTaskStatus.RUNNING.value,
                scheduled_at=now - timedelta(minutes=5),
                locked_by="crashed-node",
                locked_at=now - timedelta(minutes=5),
            )
        )

        # 2. Stranded PUBLISHING welfare packet older than lease timeout
        str_pub = await pkt_svc.create_packet(
            creator_user_id=admin_id,
            group_id=grp1_id,
            packet_type=PacketType.WELFARE,
            total_points="15.00",
            total_count=1,
            idempotency_key="p7_rec_str_pub",
            auto_publish=False,
        )
        await s.execute(
            update(RedPacket)
            .where(RedPacket.id == str_pub.id)
            .values(
                status=PacketStatus.PUBLISHING.value,
                updated_at=now - timedelta(minutes=5),
            )
        )

        # 3. Overdue ACTIVE non-round welfare packet with its expire task deleted/cancelled
        overdue_wp = await pkt_svc.create_packet(
            creator_user_id=admin_id,
            group_id=grp1_id,
            packet_type=PacketType.WELFARE,
            total_points="12.00",
            total_count=1,
            expire_minutes=1,
            idempotency_key="p7_rec_overdue_wp",
            auto_publish=True,
        )
        await s.execute(
            update(RedPacket)
            .where(RedPacket.id == overdue_wp.id)
            .values(expires_at=now - timedelta(minutes=5))
        )
        await s.execute(
            update(ScheduledTask)
            .where(
                ScheduledTask.task_type == ScheduledTaskType.PACKET_EXPIRE.value,
                ScheduledTask.reference_id == overdue_wp.id,
            )
            .values(task_status=ScheduledTaskStatus.CANCELLED.value)
        )

        # 4. Stranded BEST_LOCKED gift round
        rp = await pkt_svc.create_packet(
            creator_user_id=staff_uid,
            group_id=grp1_id,
            packet_type=PacketType.NORMAL,
            total_points="50.00",
            total_count=2,
            idempotency_key="p7_rec_round_locked",
            bot_id=bot1_id,
            auto_publish=True,
        )
        await claim_svc.claim_packet(
            packet_id=rp.id, claimer_user_id=u1_id, idempotency_key="p7_rec_rp_claim"
        )
        rnd = (
            await s.execute(select(GiftRound).where(GiftRound.packet_id == rp.id))
        ).scalar_one()
        rnd.round_status = RoundStatus.BEST_LOCKED.value
        rnd.locked_by_user_id = staff_uid

        # 5. Failed task for manual retry test
        failed_task = ScheduledTask(
            task_type=ScheduledTaskType.PACKET_EXPIRE.value,
            reference_id=999999,
            idempotency_key="p7_manual_retry_task",
            payload={},
            scheduled_at=now - timedelta(minutes=5),
            task_status=ScheduledTaskStatus.FAILED.value,
            last_error="transient",
        )
        s.add(failed_task)
        await s.commit()
        failed_task_id = failed_task.id
        sch_wp_id, str_pub_id, overdue_wp_id, rnd_id = sch_wp.id, str_pub.id, overdue_wp.id, rnd.id

    # Manual retry resets FAILED -> PENDING + writes TASK_RETRY audit log
    r_retry = await client.post(
        f"/api/v1/admin/tasks/{failed_task_id}/retry",
        headers=_headers(api_key, operator_id=admin_id),
    )
    assert r_retry.status_code == 200
    assert r_retry.json()["task_status"] == "PENDING"

    # First recovery sweep heals everything idempotently
    r_rec1 = await client.post(
        "/api/v1/admin/tasks/recover",
        headers=_headers(api_key, operator_id=admin_id),
    )
    assert r_rec1.status_code == 200
    rep1 = r_rec1.json()
    assert rep1["stale_tasks_reclaimed"] >= 1
    assert rep1["stranded_packets_recovered"] >= 2
    assert rep1["stranded_rounds_recovered"] >= 1

    async with sf() as s:
        assert (await s.get(RedPacket, sch_wp_id)).status == PacketStatus.ACTIVE.value  # type: ignore[union-attr]
        assert (await s.get(RedPacket, str_pub_id)).status == PacketStatus.ACTIVE.value  # type: ignore[union-attr]
        assert (await s.get(RedPacket, overdue_wp_id)).status == PacketStatus.REFUNDED.value  # type: ignore[union-attr]
        assert (await s.get(GiftRound, rnd_id)).round_status == RoundStatus.SUCCESS.value  # type: ignore[union-attr]
        tx_count_1 = len((await s.execute(select(PointTransaction))).scalars().all())

    # Second sweep is 100% idempotent (zero duplicate transactions)
    r_rec2 = await client.post(
        "/api/v1/admin/tasks/recover",
        headers=_headers(api_key, operator_id=admin_id),
    )
    assert r_rec2.status_code == 200
    async with sf() as s:
        tx_count_2 = len((await s.execute(select(PointTransaction))).scalars().all())
        assert tx_count_2 == tx_count_1

    # Ledger remains 100% consistent after recovery
    r_check = await client.get(
        "/api/v1/statistics/reconciliation", headers=_headers(api_key, operator_id=admin_id)
    )
    assert r_check.status_code == 200
    assert r_check.json()["is_consistent"] is True


@pytest.mark.asyncio
async def test_audit_logs_settings_auth_and_management_bot_flows(phase7_env: dict[str, Any]) -> None:
    sf = phase7_env["sf"]
    client: AsyncClient = phase7_env["client"]
    api_key = phase7_env["api_key"]
    admin_id = phase7_env["admin_id"]
    u1_id = phase7_env["u1_id"]
    grp1_id = phase7_env["grp1_id"]
    mgmt_bot_id = phase7_env["mgmt_bot_id"]
    rec_session: RecordingBotSession = phase7_env["rec_session"]

    # Auth enforcement: missing X-API-Key -> 401; non-admin -> 403
    for path in [
        "/api/v1/statistics/overview",
        "/api/v1/statistics/reconciliation",
        "/api/v1/audit-logs",
        "/api/v1/admin/settings",
        "/api/v1/admin/tasks",
        "/api/v1/admin/alerts",
    ]:
        assert (await client.get(path)).status_code == 401
        assert (await client.get(path, headers=_headers(api_key, operator_id=u1_id))).status_code == 403

    # System settings upsert + audit log query
    r_set_bad = await client.put(
        "/api/v1/admin/settings/max_assistants_per_bot",
        headers=_headers(api_key, operator_id=admin_id),
        json={"setting_value": {"value": 99}},
    )
    assert r_set_bad.status_code == 400

    r_set = await client.put(
        "/api/v1/admin/settings/p7_test_setting",
        headers=_headers(api_key, operator_id=admin_id),
        json={"setting_value": {"enabled": True}, "description": "Phase 7 测试项"},
    )
    assert r_set.status_code == 200
    assert r_set.json()["setting_value"] == {"enabled": True}

    r_logs = await client.get(
        "/api/v1/audit-logs?action_type=SYSTEM_SETTING_UPDATE&target_id=p7_test_setting",
        headers=_headers(api_key, operator_id=admin_id),
    )
    assert r_logs.status_code == 200
    assert r_logs.json()["total"] == 1
    log_id = r_logs.json()["items"][0]["id"]

    r_log_detail = await client.get(
        f"/api/v1/audit-logs/{log_id}", headers=_headers(api_key, operator_id=admin_id)
    )
    assert r_log_detail.status_code == 200
    assert r_log_detail.json()["target_id"] == "p7_test_setting"

    async def send_mgmt(payload: dict[str, Any]) -> None:
        resp = await client.post(
            f"/webhooks/telegram/{mgmt_bot_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": "p7-mgmt-secret"},
            json=payload,
        )
        assert resp.status_code == 200

    def _cb(uid_tg: int, update_id: int, cb_data: str) -> dict[str, Any]:
        return {
            "update_id": update_id,
            "callback_query": {
                "id": f"cb-p7-{update_id}",
                "from": {"id": uid_tg, "is_bot": False, "first_name": "测试"},
                "chat_instance": "ci-p7",
                "data": cb_data,
                "message": {
                    "message_id": 1,
                    "date": 1735266100,
                    "chat": {"id": uid_tg, "type": "private"},
                    "text": "menu",
                },
            },
        }

    # Staff & regular users strictly blocked from all Phase 7 mgmt callbacks
    for uid_tg, base in [(9800002, 7100), (9800003, 7200)]:
        for i, cb in enumerate(["mgmt:stats", "mgmt:settings", "mgmt:audit", "mgmt:packets:anomalies"]):
            rec_session.answers.clear()
            await send_mgmt(_cb(uid_tg, base + i, cb))
            assert any("无权限" in (a.text or "") for a in rec_session.answers)

    # Admin clicks through stats, settings, audit, group stats, welfare stats, anomalies
    for i, cb in enumerate(
        [
            "mgmt:stats",
            "mgmt:stats:overview",
            "mgmt:stats:groups",
            "mgmt:stats:welfare",
            "mgmt:stats:reconcile",
            "mgmt:stats:alerts",
            "mgmt:settings",
            "mgmt:settings:tasks:1",
            "mgmt:settings:recover",
            "mgmt:audit",
            f"mgmt:audit:detail:{log_id}",
            f"mgmt:group:stats:{grp1_id}",
            "mgmt:welfare:stats",
            "mgmt:packets:anomalies",
        ],
        start=1,
    ):
        rec_session.sent_messages.clear()
        await send_mgmt(_cb(9800001, 7300 + i, cb))
        assert len(rec_session.sent_messages) >= 1

    # Admin updates max_assistants_per_bot via Management Bot FSM
    await send_mgmt(_cb(9800001, 7400, "mgmt:settings:edit_max_assistants"))
    await send_mgmt(
        {
            "update_id": 7401,
            "message": {
                "message_id": 20,
                "date": 1735266200,
                "chat": {"id": 9800001, "type": "private"},
                "from": {"id": 9800001, "is_bot": False, "first_name": "管理员"},
                "text": "7",
            },
        }
    )
    async with sf() as s:
        row = (
            await s.execute(
                select(SystemSetting).where(SystemSetting.setting_key == "max_assistants_per_bot")
            )
        ).scalar_one()
        assert row.setting_value == {"value": 7}

    # Admin edits group min_amount via Management Bot FSM + confirmation
    rec_session.sent_messages.clear()
    await send_mgmt(_cb(9800001, 7410, f"mgmt:group:edit:{grp1_id}:min_amount"))
    await send_mgmt(
        {
            "update_id": 7411,
            "message": {
                "message_id": 21,
                "date": 1735266201,
                "chat": {"id": 9800001, "type": "private"},
                "from": {"id": 9800001, "is_bot": False, "first_name": "管理员"},
                "text": "2.50",
            },
        }
    )
    confirm_cb = rec_session.sent_messages[-1].reply_markup.inline_keyboard[0][0].callback_data  # type: ignore[union-attr]
    await send_mgmt(_cb(9800001, 7412, confirm_cb))
    async with sf() as s:
        cfg = (
            await s.execute(select(GroupBotConfig).where(GroupBotConfig.group_id == grp1_id))
        ).scalar_one()
        assert Decimal(cfg.min_packet_amount) == Decimal("2.50")
        assert cfg.config_version == 2

    # Admin creates scheduled welfare packet via Management Bot FSM
    rec_session.sent_messages.clear()
    await send_mgmt(_cb(9800001, 7420, "mgmt:welfare:schedule"))
    await send_mgmt(_cb(9800001, 7421, f"mgmt:welfare:sch_grp:{grp1_id}"))
    for seq, text_val in enumerate(["10.00", "2", "15"], start=1):
        await send_mgmt(
            {
                "update_id": 7421 + seq,
                "message": {
                    "message_id": 30 + seq,
                    "date": 1735266210 + seq,
                    "chat": {"id": 9800001, "type": "private"},
                    "from": {"id": 9800001, "is_bot": False, "first_name": "管理员"},
                    "text": text_val,
                },
            }
        )
    sch_confirm_cb = rec_session.sent_messages[-1].reply_markup.inline_keyboard[0][0].callback_data  # type: ignore[union-attr]
    await send_mgmt(_cb(9800001, 7430, sch_confirm_cb))
    async with sf() as s:
        sch_pkts = (
            await s.execute(
                select(RedPacket).where(
                    RedPacket.group_id == grp1_id,
                    RedPacket.packet_type == PacketType.WELFARE.value,
                    RedPacket.status == PacketStatus.SCHEDULED.value,
                )
            )
        ).scalars().all()
        assert len(sch_pkts) == 1
        assert Decimal(sch_pkts[0].total_points) == Decimal("10.00")
