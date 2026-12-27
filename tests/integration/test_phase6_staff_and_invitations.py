"""Integration tests for Phase 6: staff lifecycle, 1-primary/N-assistant limits, gift funds, invitations, stats isolation, manual reviews, Bots, and REST API."""

from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, date, datetime, timedelta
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
from app.core.exceptions import (
    ConflictError,
    InsufficientBalanceError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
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
    AdminRole,
    AssignmentRole,
    AssignmentStatus,
    BotType,
    GroupPermissionCode,
    GroupRoleName,
    InviteLinkStatus,
    PacketStatus,
    PacketType,
    PermissionEffect,
    RewardReviewStatus,
    ScheduledTaskType,
    StaffFundRecordType,
    StaffStatus,
    UserStatus,
)
from app.services.invitation_service import InvitationService
from app.services.packet_service import PacketService
from app.services.permission_service import PermissionService
from app.services.staff_fund_service import StaffFundService
from app.services.staff_service import StaffService
from app.services.user_display_service import UserDisplayService


class FakeVerifier:
    def __init__(self, identities: dict[str, TelegramBotIdentity]) -> None:
        self._identities = identities

    async def verify_token(self, raw_token: str) -> TelegramBotIdentity:
        if raw_token not in self._identities:
            raise ValidationError("Invalid Telegram Bot token")
        return self._identities[raw_token]


class NoopPublisher:
    async def send_group_packet_message(self, **_: object) -> int:
        return 7001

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


async def _cleanup_phase6(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    group_ids: list[int],
    bot_ids: list[int],
    user_ids: list[int],
    staff_ids: list[int],
    restore_max_assistants: bool = False,
    tg_chat_ids: list[int] | None = None,
    tg_user_ids: list[int] | None = None,
) -> None:
    async with session_factory() as s:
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
            extra_assigns = list(
                (
                    await s.execute(
                        select(BotAssignment.id).where(BotAssignment.bot_id.in_(bot_ids))
                    )
                )
                .scalars()
                .all()
            )
            assign_ids = list({*assign_ids, *extra_assigns})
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

        audit_clauses = []
        if user_ids:
            audit_clauses.append(AdminAuditLog.operator_id.in_(user_ids))
        if group_ids:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type.in_(["telegram_group", "group_bot_config", "group_permission"]),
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
        if restore_max_assistants:
            audit_clauses.append(
                and_(
                    AdminAuditLog.target_type == "system_setting",
                    AdminAuditLog.target_id == "max_assistants_per_bot",
                )
            )
            await s.execute(
                text(
                    "INSERT INTO system_settings (setting_key, setting_value, updated_by) "
                    "VALUES ('max_assistants_per_bot', '{\"value\": 5}'::jsonb, NULL) "
                    "ON CONFLICT (setting_key) DO UPDATE "
                    "SET setting_value = '{\"value\": 5}'::jsonb, updated_by = NULL"
                )
            )
        if audit_clauses:
            await s.execute(delete(AdminAuditLog).where(or_(*audit_clauses)))

        if user_ids:
            await s.execute(delete(UserActivityLog).where(UserActivityLog.user_id.in_(user_ids)))
            await s.execute(delete(AdminPermission).where(AdminPermission.user_id.in_(user_ids)))
            await s.execute(delete(AdminUser).where(AdminUser.user_id.in_(user_ids)))
            await s.execute(delete(PointTransaction).where(PointTransaction.user_id.in_(user_ids)))
            await s.execute(delete(PointAccount).where(PointAccount.user_id.in_(user_ids)))
            await s.execute(delete(User).where(User.id.in_(user_ids)))
        await s.commit()


@pytest_asyncio.fixture
async def phase6_env(
    settings: Settings,
    db_engine: AsyncEngine,
    redis_client: Redis,
) -> AsyncIterator[dict[str, Any]]:
    sf = create_session_factory(db_engine)
    enc_key = generate_encryption_key()
    cipher = TokenCipher(enc_key)
    test_settings = settings.model_copy(
        update={
            "api_secret_key": "p6-test-api-key",
            "token_encryption_key": enc_key,
            "webhook_base_url": "https://example.com",
        }
    )

    mgmt_tok = "610001:AAphase6MgmtBotToken00000000000001"
    b1_tok = "610002:AAphase6GrpBotOneToken000000000001"
    b2_tok = "610003:AAphase6GrpBotTwoToken000000000001"
    verifier = FakeVerifier(
        {
            mgmt_tok: TelegramBotIdentity(610001, "p6_mgmt_bot", "P6Mgmt"),
            b1_tok: TelegramBotIdentity(610002, "p6_grp1_bot", "P6Grp1"),
            b2_tok: TelegramBotIdentity(610003, "p6_grp2_bot", "P6Grp2"),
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

    app = create_app(test_settings)
    app.state.settings = test_settings
    app.state.db_engine = db_engine
    app.state.session_factory = sf
    app.state.redis_client = redis_client
    app.state.token_cipher = cipher
    app.state.token_verifier = verifier
    app.state.bot_manager = bot_manager

    user_ids: list[int] = []
    bot_ids: list[int] = []
    group_ids: list[int] = []
    staff_ids: list[int] = []
    tg_user_ids: list[int] = [9600001, 9600002, 9600003, 9600004, 9600005, 9600006, 9600007, 9600008, 9600009, 9600010, 9600099]
    tg_chat_ids: list[int] = [-100960001, -100960002]

    await _cleanup_phase6(
        sf,
        group_ids=[],
        bot_ids=[],
        user_ids=[],
        staff_ids=[],
        restore_max_assistants=True,
        tg_chat_ids=tg_chat_ids,
        tg_user_ids=tg_user_ids,
    )

    async with sf() as s:
        admin_u = User(telegram_user_id=9600001, username="p6_admin", first_name="管理员")
        s1_u = User(telegram_user_id=9600002, username="p6_staff1", first_name="员工甲")
        s2_u = User(telegram_user_id=9600003, username="p6_staff2", first_name="员工乙")
        s3_u = User(telegram_user_id=9600004, username="p6_staff3", first_name="员工丙")
        s4_u = User(telegram_user_id=9600005, username="p6_staff4", first_name="员工丁")
        s5_u = User(telegram_user_id=9600006, username="p6_staff5", first_name="员工戊")
        s6_u = User(telegram_user_id=9600007, username="p6_staff6", first_name="员工己")
        s7_u = User(telegram_user_id=9600008, username="p6_staff7", first_name="员工庚")
        reg_u = User(telegram_user_id=9600009, username="p6_regular", first_name="普通老用户")
        dis_u = User(
            telegram_user_id=9600010,
            username="p6_disabled",
            first_name="已禁用用户",
            status=UserStatus.DISABLED.value,
        )
        s.add_all([admin_u, s1_u, s2_u, s3_u, s4_u, s5_u, s6_u, s7_u, reg_u, dis_u])
        await s.flush()
        for u in [admin_u, s1_u, s2_u, s3_u, s4_u, s5_u, s6_u, s7_u, reg_u, dis_u]:
            s.add(PointAccount(user_id=u.id))
            user_ids.append(u.id)
        s.add(AdminUser(user_id=admin_u.id, admin_role=AdminRole.SUPER_ADMIN.value))

        mgmt_bot = TelegramBot(
            bot_type=BotType.MANAGEMENT.value,
            bot_username="p6_mgmt_bot",
            bot_name="P6Mgmt",
            telegram_bot_id=610001,
            encrypted_token=cipher.encrypt(mgmt_tok),
            webhook_secret="p6-mgmt-secret",
        )
        bot1 = TelegramBot(
            bot_type=BotType.GROUP_INTERACTION.value,
            bot_username="p6_grp1_bot",
            bot_name="P6Grp1",
            telegram_bot_id=610002,
            encrypted_token=cipher.encrypt(b1_tok),
            webhook_secret="p6-b1-secret",
        )
        bot2 = TelegramBot(
            bot_type=BotType.GROUP_INTERACTION.value,
            bot_username="p6_grp2_bot",
            bot_name="P6Grp2",
            telegram_bot_id=610003,
            encrypted_token=cipher.encrypt(b2_tok),
            webhook_secret="p6-b2-secret",
        )
        s.add_all([mgmt_bot, bot1, bot2])
        await s.flush()
        bot_ids.extend([mgmt_bot.id, bot1.id, bot2.id])

        grp1 = TelegramGroup(
            telegram_chat_id=-100960001,
            group_name="Phase6 群一",
            interaction_bot_id=bot1.id,
        )
        grp2 = TelegramGroup(
            telegram_chat_id=-100960002,
            group_name="Phase6 群二",
            interaction_bot_id=bot2.id,
        )
        s.add_all([grp1, grp2])
        await s.flush()
        group_ids.extend([grp1.id, grp2.id])
        s.add_all(
            [
                GroupBotConfig(group_id=grp1.id, enable_normal_packet=True, enable_welfare_packet=True),
                GroupBotConfig(group_id=grp2.id, enable_normal_packet=True, enable_welfare_packet=True),
            ]
        )
        await s.commit()

        admin_id = admin_u.id
        staff_user_ids = [s1_u.id, s2_u.id, s3_u.id, s4_u.id, s5_u.id, s6_u.id, s7_u.id]
        reg_user_id = reg_u.id
        dis_user_id = dis_u.id
        mgmt_bot_id = mgmt_bot.id
        bot1_id = bot1.id
        bot2_id = bot2.id
        grp1_id = grp1.id
        grp2_id = grp2.id
        bot_records = [mgmt_bot, bot1, bot2]

    for rec in bot_records:
        await bot_manager.register_and_start_bot(rec)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        try:
            yield {
                "sf": sf,
                "client": client,
                "api_key": "p6-test-api-key",
                "bot_manager": bot_manager,
                "rec_session": rec_session,
                "admin_id": admin_id,
                "staff_user_ids": staff_user_ids,
                "reg_user_id": reg_user_id,
                "dis_user_id": dis_user_id,
                "mgmt_bot_id": mgmt_bot_id,
                "bot1_id": bot1_id,
                "bot2_id": bot2_id,
                "grp1_id": grp1_id,
                "grp2_id": grp2_id,
                "user_ids": user_ids,
                "bot_ids": bot_ids,
                "group_ids": group_ids,
                "staff_ids": staff_ids,
                "tg_user_ids": tg_user_ids,
                "tg_chat_ids": tg_chat_ids,
            }
        finally:
            await bot_manager.shutdown_all()
            await _cleanup_phase6(
                sf,
                group_ids=group_ids,
                bot_ids=bot_ids,
                user_ids=user_ids,
                staff_ids=staff_ids,
                restore_max_assistants=True,
                tg_chat_ids=tg_chat_ids,
                tg_user_ids=tg_user_ids,
            )


def _api_headers(api_key: str, *, operator_id: int | None = None, tg_id: int | None = None, idem: str | None = None) -> dict[str, str]:
    headers = {"X-API-Key": api_key}
    if operator_id is not None:
        headers["X-Operator-User-Id"] = str(operator_id)
    if tg_id is not None:
        headers["X-Telegram-User-Id"] = str(tg_id)
    if idem is not None:
        headers["X-Idempotency-Key"] = idem
    return headers


@pytest.mark.asyncio
async def test_staff_lifecycle_and_soft_deactivation(phase6_env: dict[str, Any]) -> None:
    sf = phase6_env["sf"]
    admin_id = phase6_env["admin_id"]
    s1_uid = phase6_env["staff_user_ids"][0]
    dis_uid = phase6_env["dis_user_id"]
    bot1_id = phase6_env["bot1_id"]
    grp1_id = phase6_env["grp1_id"]

    async with sf() as s:
        svc = StaffService(s)
        with pytest.raises(ConflictError):
            await svc.add_staff(operator_id=admin_id, user_id=dis_uid)

        st = await svc.add_staff(operator_id=admin_id, user_id=s1_uid)
        phase6_env["staff_ids"].append(st.id)
        assert st.staff_status == StaffStatus.ACTIVE
        assert st.fund_account.available_balance == Decimal("0.00")
        assert st.fund_account.frozen_balance == Decimal("0.00")

        with pytest.raises(ConflictError):
            await svc.add_staff(operator_id=admin_id, user_id=s1_uid)

        await StaffFundService(s).allocate_funds(
            staff_id=st.id,
            amount="100.00",
            operator_id=admin_id,
            reason="初始资金",
            idempotency_key="p6_life_alloc_1",
        )
        assign = await svc.assign_bot_staff(
            bot_id=bot1_id,
            staff_id=st.id,
            assignment_role=AssignmentRole.PRIMARY,
            operator_id=admin_id,
        )
        assert assign.assignment_role == AssignmentRole.PRIMARY

        # Deactivating soft-deactivates assignments and invite links, preserving records
        inactive = await svc.update_staff_status(
            staff_id=st.id, staff_status=StaffStatus.INACTIVE, operator_id=admin_id
        )
        assert inactive.staff_status == StaffStatus.INACTIVE
        assert inactive.assignments == []
        assert inactive.fund_account.available_balance == Decimal("100.00")

        links = (
            await s.execute(select(InvitationLink).where(InvitationLink.staff_id == st.id))
        ).scalars().all()
        assert len(links) == 1
        assert links[0].status == InviteLinkStatus.INACTIVE.value
        assert links[0].group_id == grp1_id

        # Reactivate preserves fund balance
        reactivated = await svc.add_staff(operator_id=admin_id, user_id=s1_uid)
        assert reactivated.id == st.id
        assert reactivated.staff_status == StaffStatus.ACTIVE
        assert reactivated.fund_account.available_balance == Decimal("100.00")

        # Audit logs recorded
        actions = list(
            (
                await s.execute(
                    select(AdminAuditLog.action_type).where(
                        AdminAuditLog.target_type == "staff_member",
                        AdminAuditLog.target_id == str(st.id),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert actions.count("STAFF_CREATE") == 2
        assert "STAFF_STATUS_UPDATE" in actions


@pytest.mark.asyncio
async def test_bot_assignment_limits_and_dynamic_setting(phase6_env: dict[str, Any]) -> None:
    sf = phase6_env["sf"]
    client: AsyncClient = phase6_env["client"]
    api_key = phase6_env["api_key"]
    admin_id = phase6_env["admin_id"]
    mgmt_bot_id = phase6_env["mgmt_bot_id"]
    bot1_id = phase6_env["bot1_id"]
    suids = phase6_env["staff_user_ids"]

    async with sf() as s:
        svc = StaffService(s)
        staff_list = []
        for uid in suids:
            st = await svc.add_staff(operator_id=admin_id, user_id=uid)
            phase6_env["staff_ids"].append(st.id)
            staff_list.append(st)

        # Reject non-GROUP_INTERACTION bot
        with pytest.raises(ValidationError):
            await svc.assign_bot_staff(
                bot_id=mgmt_bot_id,
                staff_id=staff_list[0].id,
                assignment_role=AssignmentRole.PRIMARY,
                operator_id=admin_id,
            )

        # Exactly 1 PRIMARY allowed
        a_pri = await svc.assign_bot_staff(
            bot_id=bot1_id,
            staff_id=staff_list[0].id,
            assignment_role=AssignmentRole.PRIMARY,
            operator_id=admin_id,
        )
        with pytest.raises(ConflictError):
            await svc.assign_bot_staff(
                bot_id=bot1_id,
                staff_id=staff_list[1].id,
                assignment_role=AssignmentRole.PRIMARY,
                operator_id=admin_id,
            )
        # Duplicate assignment same bot+staff rejected
        with pytest.raises(ConflictError):
            await svc.assign_bot_staff(
                bot_id=bot1_id,
                staff_id=staff_list[0].id,
                assignment_role=AssignmentRole.ASSISTANT,
                operator_id=admin_id,
            )

        # Default max 5 assistants
        for idx in range(1, 6):
            await svc.assign_bot_staff(
                bot_id=bot1_id,
                staff_id=staff_list[idx].id,
                assignment_role=AssignmentRole.ASSISTANT,
                operator_id=admin_id,
            )
        with pytest.raises(ConflictError):
            await svc.assign_bot_staff(
                bot_id=bot1_id,
                staff_id=staff_list[6].id,
                assignment_role=AssignmentRole.ASSISTANT,
                operator_id=admin_id,
            )

        overview = await svc.get_bot_staff_overview(bot1_id)
        assert overview.max_assistants_per_bot == 5
        assert overview.primary_staff is not None
        assert overview.primary_staff.assignment_id == a_pri.assignment_id
        assert len(overview.assistants) == 5

        # Update max_assistants_per_bot dynamically to 6 via API
        r_upd = await client.put(
            "/api/v1/staff/settings/max-assistants",
            headers=_api_headers(api_key, operator_id=admin_id),
            json={"max_assistants_per_bot": 6},
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["max_assistants_per_bot"] == 6

        a6 = await svc.assign_bot_staff(
            bot_id=bot1_id,
            staff_id=staff_list[6].id,
            assignment_role=AssignmentRole.ASSISTANT,
            operator_id=admin_id,
        )
        assert a6.assignment_role == AssignmentRole.ASSISTANT

        # Remove assistant and verify slot freed
        removed = await svc.remove_bot_staff(assignment_id=a6.assignment_id, operator_id=admin_id)
        assert removed.status == AssignmentStatus.INACTIVE

        # Verify SYSTEM_SETTING_UPDATE audit
        audit_row = (
            await s.execute(
                select(AdminAuditLog).where(
                    AdminAuditLog.action_type == "SYSTEM_SETTING_UPDATE",
                    AdminAuditLog.target_id == "max_assistants_per_bot",
                )
            )
        ).scalars().first()
        assert audit_row is not None
        assert audit_row.after_data == {"value": 6}


@pytest.mark.asyncio
async def test_staff_fund_allocate_reclaim_and_packet_funding(phase6_env: dict[str, Any]) -> None:
    sf = phase6_env["sf"]
    admin_id = phase6_env["admin_id"]
    s1_uid = phase6_env["staff_user_ids"][0]
    reg_uid = phase6_env["reg_user_id"]
    grp1_id = phase6_env["grp1_id"]
    bot1_id = phase6_env["bot1_id"]

    async with sf() as s:
        st = await StaffService(s).add_staff(operator_id=admin_id, user_id=s1_uid)
        phase6_env["staff_ids"].append(st.id)
        fund_svc = StaffFundService(s)

        # Non-admin rejected
        with pytest.raises(PermissionDeniedError):
            await fund_svc.allocate_funds(
                staff_id=st.id,
                amount="50.00",
                operator_id=reg_uid,
                reason="越权",
                idempotency_key="p6_unauth_alloc",
            )

        # Allocate + idempotent replay
        r1 = await fund_svc.allocate_funds(
            staff_id=st.id,
            amount="200.50",
            operator_id=admin_id,
            reason="测试划拨",
            idempotency_key="p6_fund_alloc_1",
        )
        r2 = await fund_svc.allocate_funds(
            staff_id=st.id,
            amount="200.50",
            operator_id=admin_id,
            reason="测试划拨",
            idempotency_key="p6_fund_alloc_1",
        )
        assert not r1.is_duplicate
        assert r2.is_duplicate
        assert r1.account.available_balance == Decimal("200.50")

        # Assign staff as PRIMARY on bot1 so PermissionRepository resolves GroupRoleName.STAFF
        await StaffService(s).assign_bot_staff(
            bot_id=bot1_id,
            staff_id=st.id,
            assignment_role=AssignmentRole.PRIMARY,
            operator_id=admin_id,
        )

        # Grant PACKET_CREATE permission to STAFF role
        await PermissionService(s).set_group_permission(
            group_id=grp1_id,
            role_name=GroupRoleName.STAFF,
            permission_code=GroupPermissionCode.PACKET_CREATE,
            effect=PermissionEffect.ALLOW,
            operator_id=admin_id,
        )

        pkt_svc = PacketService(s, publisher=NoopPublisher())
        # Immediate packet debits 80.50 from available
        await pkt_svc.create_packet(
            creator_user_id=s1_uid,
            group_id=grp1_id,
            packet_type=PacketType.NORMAL,
            total_points="80.50",
            total_count=5,
            expire_minutes=10,
            idempotency_key="p6_staff_imm_pkt",
            bot_id=bot1_id,
            auto_publish=True,
        )
        # Scheduled packet freezes 100.00 -> available=20.00, frozen=100.00
        await pkt_svc.create_packet(
            creator_user_id=s1_uid,
            group_id=grp1_id,
            packet_type=PacketType.NORMAL,
            total_points="100.00",
            total_count=5,
            expire_minutes=10,
            scheduled_at=datetime.now(UTC) + timedelta(minutes=30),
            idempotency_key="p6_staff_sch_pkt",
            bot_id=bot1_id,
            auto_publish=False,
        )
        summary = await fund_svc.get_account_summary(st.id)
        assert summary.available_balance == Decimal("20.00")
        assert summary.frozen_balance == Decimal("100.00")
        assert summary.total_balance == Decimal("120.00")

        # Reclaim strictly refuses touching frozen balance, blank reason, non-admin
        with pytest.raises(InsufficientBalanceError):
            await fund_svc.reclaim_funds(
                staff_id=st.id,
                amount="25.00",
                operator_id=admin_id,
                reason="尝试回收冻结资金",
                idempotency_key="p6_reclaim_frozen",
            )
        with pytest.raises(ValidationError):
            await fund_svc.reclaim_funds(
                staff_id=st.id,
                amount="5.00",
                operator_id=admin_id,
                reason="   ",
                idempotency_key="p6_reclaim_blank",
            )
        with pytest.raises(PermissionDeniedError):
            await fund_svc.reclaim_funds(
                staff_id=st.id,
                amount="5.00",
                operator_id=reg_uid,
                reason="越权回收",
                idempotency_key="p6_reclaim_unauth",
            )

        # Valid reclaim writes negative ADMIN_RECLAIM ledger + audit
        rec = await fund_svc.reclaim_funds(
            staff_id=st.id,
            amount="15.25",
            operator_id=admin_id,
            reason="月末回笼",
            idempotency_key="p6_reclaim_ok",
        )
        assert rec.record.record_type == StaffFundRecordType.ADMIN_RECLAIM.value
        assert rec.record.amount == Decimal("-15.25")
        assert rec.account.available_balance == Decimal("4.75")
        assert rec.account.frozen_balance == Decimal("100.00")

        filtered = await fund_svc.list_records(st.id, record_type=StaffFundRecordType.ADMIN_RECLAIM)
        assert filtered.total == 1
        assert filtered.items[0].amount == Decimal("-15.25")


@pytest.mark.asyncio
async def test_invitation_links_deep_link_and_first_touch_attribution(phase6_env: dict[str, Any]) -> None:
    sf = phase6_env["sf"]
    client: AsyncClient = phase6_env["client"]
    api_key = phase6_env["api_key"]
    admin_id = phase6_env["admin_id"]
    s1_uid, s2_uid = phase6_env["staff_user_ids"][0], phase6_env["staff_user_ids"][1]
    bot1_id = phase6_env["bot1_id"]
    bot2_id = phase6_env["bot2_id"]
    grp1_id = phase6_env["grp1_id"]
    rec_session: RecordingBotSession = phase6_env["rec_session"]

    async with sf() as s:
        staff_svc = StaffService(s)
        inv_svc = InvitationService(s)
        st1 = await staff_svc.add_staff(operator_id=admin_id, user_id=s1_uid)
        st2 = await staff_svc.add_staff(operator_id=admin_id, user_id=s2_uid)
        phase6_env["staff_ids"].extend([st1.id, st2.id])

        # Unassigned staff rejected
        with pytest.raises(PermissionDeniedError):
            await inv_svc.get_or_create_primary_link(
                staff_id=st1.id, bot_id=bot1_id, group_id=grp1_id, actor_user_id=admin_id
            )

        await staff_svc.assign_bot_staff(
            bot_id=bot1_id, staff_id=st1.id, assignment_role=AssignmentRole.PRIMARY, operator_id=admin_id
        )
        await staff_svc.assign_bot_staff(
            bot_id=bot1_id, staff_id=st2.id, assignment_role=AssignmentRole.ASSISTANT, operator_id=admin_id
        )

        link1 = await inv_svc.get_or_create_primary_link(
            staff_id=st1.id, bot_id=bot1_id, group_id=grp1_id, actor_user_id=s1_uid
        )
        link2 = await inv_svc.get_or_create_primary_link(
            staff_id=st2.id, bot_id=bot1_id, group_id=grp1_id, actor_user_id=s2_uid
        )
        assert link1.invite_code != link2.invite_code
        assert link1.deep_link_url == f"https://t.me/p6_grp1_bot?start={link1.invite_code}"

        # Brand-new user arrives via Group Interaction Bot webhook /start <invite_code>
        new_tg_id = 9600099
        rec_session.sent_messages.clear()
        wh_ok = await client.post(
            f"/webhooks/telegram/{bot1_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": "p6-b1-secret"},
            json={
                "update_id": 6001,
                "message": {
                    "message_id": 1,
                    "date": 1735266000,
                    "chat": {"id": new_tg_id, "type": "private"},
                    "from": {"id": new_tg_id, "is_bot": False, "first_name": "新人小王"},
                    "text": f"/start {link1.invite_code}",
                    "entities": [{"offset": 0, "length": 6, "type": "bot_command"}],
                },
            },
        )
        assert wh_ok.status_code == 200
        assert any("Phase6 群一" in m.text for m in rec_session.sent_messages)

        # /start without payload keeps default message
        rec_session.sent_messages.clear()
        wh_plain = await client.post(
            f"/webhooks/telegram/{bot1_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": "p6-b1-secret"},
            json={
                "update_id": 6002,
                "message": {
                    "message_id": 2,
                    "date": 1735266001,
                    "chat": {"id": new_tg_id, "type": "private"},
                    "from": {"id": new_tg_id, "is_bot": False, "first_name": "新人小王"},
                    "text": "/start",
                    "entities": [{"offset": 0, "length": 6, "type": "bot_command"}],
                },
            },
        )
        assert wh_plain.status_code == 200
        assert any("请在已绑定的 Telegram 群组中使用本互动 Bot" in m.text for m in rec_session.sent_messages)

        # Spoofed cross-bot invite code rejected on webhook & API
        rec_session.sent_messages.clear()
        wh_spoof = await client.post(
            f"/webhooks/telegram/{bot2_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": "p6-b2-secret"},
            json={
                "update_id": 6003,
                "message": {
                    "message_id": 3,
                    "date": 1735266002,
                    "chat": {"id": new_tg_id, "type": "private"},
                    "from": {"id": new_tg_id, "is_bot": False, "first_name": "新人小王"},
                    "text": f"/start {link1.invite_code}",
                    "entities": [{"offset": 0, "length": 6, "type": "bot_command"}],
                },
            },
        )
        assert wh_spoof.status_code == 200
        assert any("邀请链接无效或已停用" in m.text for m in rec_session.sent_messages)

        r_spoof_api = await client.post(
            "/api/v1/invitations/visits",
            headers=_api_headers(api_key),
            json={"invite_code": link1.invite_code, "telegram_user_id": new_tg_id, "bot_id": bot2_id},
        )
        assert r_spoof_api.status_code == 403

        # Repeat click on link1 + click on link2 preserve permanent Staff 1 attribution
        v_repeat = await inv_svc.record_visit(
            invite_code=link1.invite_code, telegram_user_id=new_tg_id, first_name="新人小王", bot_id=bot1_id
        )
        assert not v_repeat.is_new_user
        assert not v_repeat.is_new_attribution
        assert v_repeat.attributed_staff_id == st1.id

        v_other = await inv_svc.record_visit(
            invite_code=link2.invite_code, telegram_user_id=new_tg_id, first_name="新人小王", bot_id=bot1_id
        )
        assert not v_other.is_new_user
        assert not v_other.is_new_attribution
        assert v_other.attributed_staff_id == st1.id

        # Pre-existing user clicking link1 records visit only (no attribution)
        v_old = await inv_svc.record_visit(
            invite_code=link1.invite_code, telegram_user_id=9600009, first_name="普通老用户", bot_id=bot1_id
        )
        assert not v_old.is_new_user
        assert not v_old.attributed

        # Staff self-click records visit only (no self-attribution)
        v_self = await inv_svc.record_visit(
            invite_code=link1.invite_code, telegram_user_id=9600002, first_name="员工甲", bot_id=bot1_id
        )
        assert not v_self.is_new_attribution
        assert not v_self.attributed

        # Statistics separate visits from new users
        stats = await inv_svc.get_statistics(actor_user_id=s1_uid)
        assert stats.total_links == 1
        assert stats.total_visits == 4  # new_tg_id x2 + old + self
        assert stats.total_new_users == 1

        # Attributions mask Telegram IDs
        attrs = await inv_svc.list_attributions(actor_user_id=s1_uid)
        assert attrs.total == 1
        assert attrs.items[0].user_public_display == UserDisplayService.get_public_user_display(
            new_tg_id, "新人小王"
        )
        assert str(new_tg_id) not in attrs.items[0].user_public_display

        # Deactivate link blocks future visits
        r_deact = await client.post(
            f"/api/v1/invitations/{link2.id}/deactivate",
            headers=_api_headers(api_key, operator_id=admin_id),
        )
        assert r_deact.status_code == 200
        with pytest.raises(NotFoundError):
            await inv_svc.record_visit(invite_code=link2.invite_code, telegram_user_id=9600009, bot_id=bot1_id)


@pytest.mark.asyncio
async def test_statistics_isolation_and_activity_separation(phase6_env: dict[str, Any]) -> None:
    sf = phase6_env["sf"]
    admin_id = phase6_env["admin_id"]
    s1_uid, s2_uid = phase6_env["staff_user_ids"][0], phase6_env["staff_user_ids"][1]
    reg_uid = phase6_env["reg_user_id"]
    bot1_id, bot2_id = phase6_env["bot1_id"], phase6_env["bot2_id"]
    grp1_id, grp2_id = phase6_env["grp1_id"], phase6_env["grp2_id"]

    async with sf() as s:
        staff_svc = StaffService(s)
        st1 = await staff_svc.add_staff(operator_id=admin_id, user_id=s1_uid)
        st2 = await staff_svc.add_staff(operator_id=admin_id, user_id=s2_uid)
        phase6_env["staff_ids"].extend([st1.id, st2.id])

        await staff_svc.assign_bot_staff(
            bot_id=bot1_id, staff_id=st1.id, assignment_role=AssignmentRole.PRIMARY, operator_id=admin_id
        )
        await staff_svc.assign_bot_staff(
            bot_id=bot2_id, staff_id=st2.id, assignment_role=AssignmentRole.PRIMARY, operator_id=admin_id
        )

        # Create 3 attributed visitors (u_a & u_b -> st1/grp1; u_c -> st2/grp2)
        new_tg_ids = [9600081, 9600082, 9600083]
        phase6_env["tg_user_ids"].extend(new_tg_ids)
        inv_svc = InvitationService(s)
        link1 = await inv_svc.get_or_create_primary_link(
            staff_id=st1.id, bot_id=bot1_id, group_id=grp1_id, actor_user_id=admin_id
        )
        link2 = await inv_svc.get_or_create_primary_link(
            staff_id=st2.id, bot_id=bot2_id, group_id=grp2_id, actor_user_id=admin_id
        )
        u_a = await inv_svc.record_visit(
            invite_code=link1.invite_code,
            telegram_user_id=9600081,
            first_name="统计用户A",
            bot_id=bot1_id,
        )
        u_b = await inv_svc.record_visit(
            invite_code=link1.invite_code,
            telegram_user_id=9600082,
            first_name="统计用户B",
            bot_id=bot1_id,
        )
        u_c = await inv_svc.record_visit(
            invite_code=link2.invite_code,
            telegram_user_id=9600083,
            first_name="统计用户C",
            bot_id=bot2_id,
        )

        # Activity logs: u_a INTERACTION+SERVICE, u_b SERVICE only, u_c INTERACTION+SERVICE in grp2
        s.add_all(
            [
                UserActivityLog(
                    user_id=u_a.user_id,
                    bot_id=bot1_id,
                    group_id=grp1_id,
                    activity_type=ActivityType.INTERACTION_ACTIVE.value,
                    action_name="packet_claim",
                ),
                UserActivityLog(
                    user_id=u_a.user_id,
                    bot_id=None,
                    group_id=None,
                    activity_type=ActivityType.SERVICE_ACTIVE.value,
                    action_name="balance_query",
                ),
                UserActivityLog(
                    user_id=u_b.user_id,
                    bot_id=None,
                    group_id=None,
                    activity_type=ActivityType.SERVICE_ACTIVE.value,
                    action_name="balance_query",
                ),
                UserActivityLog(
                    user_id=u_c.user_id,
                    bot_id=bot2_id,
                    group_id=grp2_id,
                    activity_type=ActivityType.INTERACTION_ACTIVE.value,
                    action_name="packet_claim",
                ),
                UserActivityLog(
                    user_id=u_c.user_id,
                    bot_id=None,
                    group_id=None,
                    activity_type=ActivityType.SERVICE_ACTIVE.value,
                    action_name="balance_query",
                ),
            ]
        )
        await s.commit()

        # Staff 1 stats separate INTERACTION_ACTIVE (1) vs SERVICE_ACTIVE (2), union=2, zero leak from grp2
        st1_stats = await staff_svc.get_staff_statistics(
            staff_id=st1.id, actor_user_id=s1_uid, sync_snapshot=True
        )
        assert st1_stats.total_invite_visits == 2
        assert st1_stats.total_new_users == 2
        assert st1_stats.total_interaction_active_users == 1
        assert st1_stats.total_service_active_users == 2
        assert st1_stats.total_active_users == 2
        assert len(st1_stats.groups) == 1
        assert st1_stats.groups[0].group_id == grp1_id

        # Verify snapshot persisted in staff_statistics
        snap = (
            await s.execute(
                select(StaffStatistic).where(
                    StaffStatistic.staff_id == st1.id, StaffStatistic.group_id == grp1_id
                )
            )
        ).scalars().first()
        assert snap is not None
        assert snap.invite_visits_count == 2
        assert snap.new_users_count == 2
        assert snap.active_users_count == 2

        # Cross-staff and unassigned-group queries rejected
        with pytest.raises(PermissionDeniedError):
            await staff_svc.get_staff_statistics(staff_id=st2.id, actor_user_id=s1_uid)
        with pytest.raises(PermissionDeniedError):
            await staff_svc.get_staff_statistics(
                staff_id=st1.id, actor_user_id=s1_uid, group_id=grp2_id
            )

        # Explicit STATISTICS_VIEW = DENY override blocks Staff 1
        await PermissionService(s).set_group_permission(
            group_id=grp1_id,
            user_id=s1_uid,
            permission_code=GroupPermissionCode.STATISTICS_VIEW,
            effect=PermissionEffect.DENY,
            operator_id=admin_id,
        )
        with pytest.raises(PermissionDeniedError):
            await staff_svc.get_staff_statistics(
                staff_id=st1.id, actor_user_id=s1_uid, group_id=grp1_id
            )
        empty_agg = await staff_svc.get_staff_statistics(
            staff_id=st1.id, actor_user_id=s1_uid, sync_snapshot=False
        )
        assert empty_agg.groups == []


@pytest.mark.asyncio
async def test_manual_reward_review_no_auto_payout(phase6_env: dict[str, Any]) -> None:
    sf = phase6_env["sf"]
    admin_id = phase6_env["admin_id"]
    s1_uid, s2_uid = phase6_env["staff_user_ids"][0], phase6_env["staff_user_ids"][1]

    async with sf() as s:
        svc = StaffService(s)
        st1 = await svc.add_staff(operator_id=admin_id, user_id=s1_uid)
        st2 = await svc.add_staff(operator_id=admin_id, user_id=s2_uid)
        phase6_env["staff_ids"].extend([st1.id, st2.id])

        rev1 = await svc.create_reward_review(
            staff_id=st1.id,
            period_start=date(2026, 12, 1),
            period_end=date(2026, 12, 7),
            reward_points="50.00",
            review_note="周度表现",
            operator_id=admin_id,
        )
        assert rev1.review_status == RewardReviewStatus.PENDING

        decided = await svc.decide_reward_review(
            review_id=rev1.id,
            review_status=RewardReviewStatus.APPROVED,
            review_note="核准通过（手动）",
            operator_id=admin_id,
        )
        assert decided.review_status == RewardReviewStatus.APPROVED
        assert decided.reviewer_id == admin_id

        # Duplicate decision rejected
        with pytest.raises(ConflictError):
            await svc.decide_reward_review(
                review_id=rev1.id,
                review_status=RewardReviewStatus.REJECTED,
                operator_id=admin_id,
            )

        # ZERO auto-commission / auto-payout to user PointAccount or StaffFundAccount
        pa = (await s.execute(select(PointAccount).where(PointAccount.user_id == s1_uid))).scalar_one()
        fa = (await s.execute(select(StaffFundAccount).where(StaffFundAccount.staff_id == st1.id))).scalar_one()
        assert Decimal(pa.available_balance) == Decimal("0.00")
        assert Decimal(fa.available_balance) == Decimal("0.00")

        # Staff can only list own reviews
        own_list = await svc.list_reward_reviews(actor_user_id=s1_uid)
        assert own_list.total == 1
        with pytest.raises(PermissionDeniedError):
            await svc.list_reward_reviews(actor_user_id=s1_uid, staff_id=st2.id)


@pytest.mark.asyncio
async def test_management_bot_staff_menu_and_admin_flows(phase6_env: dict[str, Any]) -> None:
    sf = phase6_env["sf"]
    client: AsyncClient = phase6_env["client"]
    mgmt_bot_id = phase6_env["mgmt_bot_id"]
    bot1_id = phase6_env["bot1_id"]
    grp1_id = phase6_env["grp1_id"]
    admin_id = phase6_env["admin_id"]
    s1_uid = phase6_env["staff_user_ids"][0]
    rec_session: RecordingBotSession = phase6_env["rec_session"]

    async with sf() as s:
        st1 = await StaffService(s).add_staff(operator_id=admin_id, user_id=s1_uid)
        phase6_env["staff_ids"].append(st1.id)
        await StaffService(s).assign_bot_staff(
            bot_id=bot1_id, staff_id=st1.id, assignment_role=AssignmentRole.PRIMARY, operator_id=admin_id
        )

    async def send_mgmt_update(payload: dict[str, Any]) -> None:
        resp = await client.post(
            f"/webhooks/telegram/{mgmt_bot_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": "p6-mgmt-secret"},
            json=payload,
        )
        assert resp.status_code == 200

    # Regular user denied
    rec_session.sent_messages.clear()
    await send_mgmt_update(
        {
            "update_id": 6101,
            "message": {
                "message_id": 10,
                "date": 1735266100,
                "chat": {"id": 9600009, "type": "private"},
                "from": {"id": 9600009, "is_bot": False, "first_name": "普通老用户"},
                "text": "/start",
                "entities": [{"offset": 0, "length": 6, "type": "bot_command"}],
            },
        }
    )
    assert any("无权限访问管理后台" in m.text for m in rec_session.sent_messages)

    # Staff gets restricted menu
    rec_session.sent_messages.clear()
    await send_mgmt_update(
        {
            "update_id": 6102,
            "message": {
                "message_id": 11,
                "date": 1735266101,
                "chat": {"id": 9600002, "type": "private"},
                "from": {"id": 9600002, "is_bot": False, "first_name": "员工甲"},
                "text": "/start",
                "entities": [{"offset": 0, "length": 6, "type": "bot_command"}],
            },
        }
    )
    assert any("工作人员工作台（受限菜单）" in m.text for m in rec_session.sent_messages)

    # Staff restricted callbacks work
    for idx, cb_data in enumerate(["staff:fund", "staff:invites", "staff:stats", "staff:reviews"], start=1):
        rec_session.sent_messages.clear()
        await send_mgmt_update(
            {
                "update_id": 6110 + idx,
                "callback_query": {
                    "id": f"cb-staff-{idx}",
                    "from": {"id": 9600002, "is_bot": False, "first_name": "员工甲"},
                    "chat_instance": "ci-p6",
                    "data": cb_data,
                    "message": {
                        "message_id": 11,
                        "date": 1735266101,
                        "chat": {"id": 9600002, "type": "private"},
                        "text": "menu",
                    },
                },
            }
        )
        assert len(rec_session.sent_messages) >= 1

    # Staff denied from admin callbacks
    for idx, cb_data in enumerate(["mgmt:home", "mgmt:staff", "mgmt:users", "mgmt:bots"], start=1):
        rec_session.answers.clear()
        await send_mgmt_update(
            {
                "update_id": 6120 + idx,
                "callback_query": {
                    "id": f"cb-deny-{idx}",
                    "from": {"id": 9600002, "is_bot": False, "first_name": "员工甲"},
                    "chat_instance": "ci-p6",
                    "data": cb_data,
                    "message": {
                        "message_id": 11,
                        "date": 1735266101,
                        "chat": {"id": 9600002, "type": "private"},
                        "text": "menu",
                    },
                },
            }
        )
        assert any("无权限" in (a.text or "") for a in rec_session.answers)

    # Admin accesses staff management & group detail (shows PRIMARY & ASSISTANT X/Y)
    rec_session.sent_messages.clear()
    await send_mgmt_update(
        {
            "update_id": 6130,
            "callback_query": {
                "id": "cb-adm-staff",
                "from": {"id": 9600001, "is_bot": False, "first_name": "管理员"},
                "chat_instance": "ci-p6",
                "data": "mgmt:staff",
                "message": {
                    "message_id": 1,
                    "date": 1735266101,
                    "chat": {"id": 9600001, "type": "private"},
                    "text": "admin",
                },
            },
        }
    )
    assert any("工作人员管理" in m.text for m in rec_session.sent_messages)

    rec_session.sent_messages.clear()
    await send_mgmt_update(
        {
            "update_id": 6131,
            "callback_query": {
                "id": "cb-adm-grp",
                "from": {"id": 9600001, "is_bot": False, "first_name": "管理员"},
                "chat_instance": "ci-p6",
                "data": f"mgmt:group:detail:{grp1_id}",
                "message": {
                    "message_id": 1,
                    "date": 1735266101,
                    "chat": {"id": 9600001, "type": "private"},
                    "text": "admin",
                },
            },
        }
    )
    assert any("主要负责人" in m.text and "协助人员" in m.text for m in rec_session.sent_messages)


@pytest.mark.asyncio
async def test_rest_api_auth_and_endpoints(phase6_env: dict[str, Any]) -> None:
    client: AsyncClient = phase6_env["client"]
    api_key = phase6_env["api_key"]
    admin_id = phase6_env["admin_id"]
    s1_uid = phase6_env["staff_user_ids"][0]
    bot1_id = phase6_env["bot1_id"]
    grp1_id = phase6_env["grp1_id"]

    # Missing X-API-Key -> 401
    assert (await client.get("/api/v1/staff")).status_code == 401
    assert (await client.get("/api/v1/invitations")).status_code == 401

    # Add staff -> allocate -> reclaim -> assign -> list links -> stats -> reward review
    r_add = await client.post(
        "/api/v1/staff",
        headers=_api_headers(api_key, operator_id=admin_id),
        json={"user_id": s1_uid},
    )
    assert r_add.status_code == 201
    st_id = r_add.json()["id"]
    phase6_env["staff_ids"].append(st_id)

    r_alloc = await client.post(
        f"/api/v1/staff/{st_id}/fund-account/allocate",
        headers=_api_headers(api_key, operator_id=admin_id, idem="p6_api_alloc_1"),
        json={"amount": "120.00", "reason": "API 划拨"},
    )
    assert r_alloc.status_code == 200
    assert Decimal(r_alloc.json()["account"]["available_balance"]) == Decimal("120.00")

    r_reclaim = await client.post(
        f"/api/v1/staff/{st_id}/fund-account/reclaim",
        headers=_api_headers(api_key, operator_id=admin_id, idem="p6_api_reclaim_1"),
        json={"amount": "20.00", "reason": "API 回收"},
    )
    assert r_reclaim.status_code == 200
    assert Decimal(r_reclaim.json()["account"]["available_balance"]) == Decimal("100.00")

    r_assign = await client.post(
        "/api/v1/staff/assignments",
        headers=_api_headers(api_key, operator_id=admin_id),
        json={"bot_id": bot1_id, "staff_id": st_id, "assignment_role": "PRIMARY"},
    )
    assert r_assign.status_code == 201

    r_overview = await client.get(
        f"/api/v1/staff/bots/{bot1_id}/overview",
        headers=_api_headers(api_key),
    )
    assert r_overview.status_code == 200
    assert r_overview.json()["primary_staff"]["staff_id"] == st_id

    r_links = await client.get(
        "/api/v1/invitations",
        headers=_api_headers(api_key, tg_id=9600002),
    )
    assert r_links.status_code == 200
    assert r_links.json()["total"] == 1
    assert r_links.json()["items"][0]["group_id"] == grp1_id

    r_stats = await client.get(
        f"/api/v1/staff/{st_id}/statistics",
        headers=_api_headers(api_key, tg_id=9600002),
    )
    assert r_stats.status_code == 200
    assert len(r_stats.json()["groups"]) == 1

    r_rev = await client.post(
        "/api/v1/staff/reward-reviews",
        headers=_api_headers(api_key, operator_id=admin_id),
        json={
            "staff_id": st_id,
            "period_start": "2026-12-01",
            "period_end": "2026-12-07",
            "reward_points": "10.50",
        },
    )
    assert r_rev.status_code == 201
    rev_id = r_rev.json()["id"]

    r_dec = await client.post(
        f"/api/v1/staff/reward-reviews/{rev_id}/decide",
        headers=_api_headers(api_key, operator_id=admin_id),
        json={"review_status": "REJECTED", "review_note": "示例拒绝"},
    )
    assert r_dec.status_code == 200
    assert r_dec.json()["review_status"] == "REJECTED"
