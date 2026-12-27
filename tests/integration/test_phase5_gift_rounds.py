"""Integration tests for Phase 5: gift rounds, best claimant, 18 events, next-round flow, rollback, recovery, API, and Bots."""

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
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.bots.manager import BotManager
from app.bots.telegram_client import TelegramBotIdentity
from app.config import Settings
from app.core.database import create_session_factory
from app.core.exceptions import (
    ConflictError,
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
    BotAssignment,
    GiftRound,
    GiftRoundEvent,
    GiftRoundResult,
    GroupBotConfig,
    GroupPermission,
    PointAccount,
    PointTransaction,
    RedPacket,
    RedPacketClaim,
    ScheduledTask,
    StaffFundAccount,
    StaffFundRecord,
    StaffMember,
    TelegramBot,
    TelegramGroup,
    User,
    UserActivityLog,
)
from app.models.enums import (
    AdminPermissionCode,
    AdminRole,
    AssignmentRole,
    BotType,
    ClaimStatus,
    FundingSourceType,
    GroupPermissionCode,
    GroupRoleName,
    LockTriggerType,
    NextRoundOfferChannel,
    NextRoundStatus,
    PacketStatus,
    PacketType,
    PermissionEffect,
    PointTransactionType,
    RoundEventType,
    RoundStatus,
    ScheduledTaskStatus,
    ScheduledTaskType,
    StaffFundRecordType,
)
from app.schemas.group import GroupConfigUpdateRequest
from app.services.claim_service import ClaimService
from app.services.group_service import GroupService
from app.services.packet_service import PacketService
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.round_service import RoundService
from app.services.staff_fund_service import StaffFundService
from app.tasks.packet_tasks import PacketTaskProcessor
from app.tasks.round_tasks import RoundTaskProcessor


class FakeVerifier:
    def __init__(self, identities: dict[str, TelegramBotIdentity]) -> None:
        self._identities = identities

    async def verify_token(self, raw_token: str) -> TelegramBotIdentity:
        if raw_token not in self._identities:
            raise ValidationError("Invalid Telegram Bot token")
        return self._identities[raw_token]


class FlakyPublisher:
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
            raise RuntimeError(f"Send failed #{self.attempts}")
        msg_id = 8000 + self.attempts
        self.sent.append(
            {
                "bot_id": bot_id,
                "chat_id": chat_id,
                "message_id": msg_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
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
            {
                "bot_id": bot_id,
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return True


class FakeOfferNotifier:
    def __init__(self, *, succeed: bool = True) -> None:
        self.succeed = succeed
        self.sent: list[dict[str, Any]] = []

    async def send_private_offer_message(
        self,
        *,
        telegram_user_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> int | None:
        if not self.succeed:
            return None
        msg_id = 9000 + len(self.sent) + 1
        self.sent.append(
            {
                "telegram_user_id": telegram_user_id,
                "message_id": msg_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return msg_id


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
                    "chat": {"id": method.chat_id, "type": "supergroup" if method.chat_id < 0 else "private"},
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


async def _cleanup_env(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    group_ids: list[int],
    bot_ids: list[int],
    user_ids: list[int],
    staff_ids: list[int],
) -> None:
    async with session_factory() as s:
        pkt_ids: list[int] = []
        rnd_ids: list[int] = []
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
                # Break self-referencing FKs before deleting GiftRound rows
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
            await s.execute(delete(GroupPermission).where(GroupPermission.group_id.in_(group_ids)))
            await s.execute(delete(GroupBotConfig).where(GroupBotConfig.group_id.in_(group_ids)))
            await s.execute(delete(TelegramGroup).where(TelegramGroup.id.in_(group_ids)))

        if bot_ids:
            await s.execute(delete(BotAssignment).where(BotAssignment.bot_id.in_(bot_ids)))
            await s.execute(delete(UserActivityLog).where(UserActivityLog.bot_id.in_(bot_ids)))
            await s.execute(delete(TelegramBot).where(TelegramBot.id.in_(bot_ids)))

        if staff_ids:
            await s.execute(delete(StaffFundRecord).where(StaffFundRecord.staff_id.in_(staff_ids)))
            await s.execute(delete(StaffFundAccount).where(StaffFundAccount.staff_id.in_(staff_ids)))
            await s.execute(delete(StaffMember).where(StaffMember.id.in_(staff_ids)))

        if user_ids:
            await s.execute(delete(UserActivityLog).where(UserActivityLog.user_id.in_(user_ids)))
            audit_clauses = [AdminAuditLog.operator_id.in_(user_ids)]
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
            await s.execute(
                delete(AdminPermission).where(
                    or_(
                        AdminPermission.user_id.in_(user_ids),
                        AdminPermission.updated_by.in_(user_ids),
                    )
                )
            )
            await s.execute(delete(PointTransaction).where(PointTransaction.user_id.in_(user_ids)))
            await s.execute(delete(PointAccount).where(PointAccount.user_id.in_(user_ids)))
            await s.execute(delete(AdminUser).where(AdminUser.user_id.in_(user_ids)))
            await s.execute(delete(User).where(User.id.in_(user_ids)))
        await s.commit()


async def _seed_round_world(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    tag: int,
    threshold: str = "50.00",
    staff_balance: str = "1000.00",
) -> dict[str, Any]:
    """Create admin, staff (+fund account), 4 users, group bot, bound group with enable_gift_round=True."""
    base_tg = 9600000 + tag * 100
    async with session_factory() as s:
        admin = User(telegram_user_id=base_tg + 1, first_name="管理员")
        staff_user = User(telegram_user_id=base_tg + 2, first_name="工作人员")
        u1 = User(telegram_user_id=base_tg + 3, first_name="张三")
        u2 = User(telegram_user_id=base_tg + 4, first_name="李四")
        u3 = User(telegram_user_id=base_tg + 5, first_name="王五")
        u4 = User(telegram_user_id=base_tg + 6, first_name="赵六")
        s.add_all([admin, staff_user, u1, u2, u3, u4])
        await s.flush()
        all_uids = [admin.id, staff_user.id, u1.id, u2.id, u3.id, u4.id]
        s.add_all([PointAccount(user_id=uid) for uid in all_uids])

        s.add(AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value))
        staff = StaffMember(user_id=staff_user.id)
        s.add(staff)
        await s.flush()
        await s.commit()

    async with session_factory() as s:
        bot = TelegramBot(
            telegram_bot_id=base_tg + 90,
            bot_name=f"RoundBot{tag}",
            bot_username=f"round_bot_{tag}",
            bot_type=BotType.GROUP_INTERACTION.value,
            encrypted_token="enc",
        )
        s.add(bot)
        await s.flush()
        grp = TelegramGroup(
            telegram_chat_id=-(1009600000 + tag * 100),
            group_name=f"RoundGroup{tag}",
            interaction_bot_id=bot.id,
        )
        s.add(grp)
        await s.flush()
        s.add(
            GroupBotConfig(
                group_id=grp.id,
                enable_normal_packet=True,
                enable_welfare_packet=True,
                enable_gift_round=True,
                participation_balance_threshold=Decimal(threshold),
                min_packet_amount=Decimal("1.00"),
                max_packet_amount=Decimal("500.00"),
                default_packet_count=3,
                min_packet_count=1,
                max_packet_count=20,
                default_expire_minutes=10,
            )
        )
        s.add(
            BotAssignment(
                bot_id=bot.id,
                staff_id=staff.id,
                assignment_role=AssignmentRole.PRIMARY.value,
            )
        )
        await s.commit()

        perm_svc = PermissionService(s)
        await perm_svc.set_admin_permission(
            permission_code=AdminPermissionCode.POINT_GRANT,
            effect=PermissionEffect.ALLOW,
            user_id=admin.id,
            operator_id=admin.id,
        )
        await perm_svc.set_admin_permission(
            permission_code=AdminPermissionCode.POINT_DEDUCT,
            effect=PermissionEffect.ALLOW,
            user_id=admin.id,
            operator_id=admin.id,
        )
        await perm_svc.set_group_permission(
            group_id=grp.id,
            permission_code=GroupPermissionCode.PACKET_CREATE,
            effect=PermissionEffect.ALLOW,
            role_name=GroupRoleName.STAFF,
            operator_id=admin.id,
        )
        await perm_svc.set_group_permission(
            group_id=grp.id,
            permission_code=GroupPermissionCode.PACKET_CREATE,
            effect=PermissionEffect.ALLOW,
            role_name=GroupRoleName.USER,
            operator_id=admin.id,
        )
        await perm_svc.set_group_permission(
            group_id=grp.id,
            permission_code=GroupPermissionCode.ROUND_MANAGE,
            effect=PermissionEffect.ALLOW,
            role_name=GroupRoleName.ADMIN,
            operator_id=admin.id,
        )
        await StaffFundService(s).allocate_funds(
            staff_id=staff.id,
            operator_id=admin.id,
            amount=Decimal(staff_balance),
            idempotency_key=f"seed_staff_{tag}",
            reason="seed staff funds",
        )
        return {
            "admin_id": admin.id,
            "admin_tg": admin.telegram_user_id,
            "staff_id": staff.id,
            "staff_user_id": staff_user.id,
            "staff_tg": staff_user.telegram_user_id,
            "u1_id": u1.id,
            "u1_tg": u1.telegram_user_id,
            "u2_id": u2.id,
            "u2_tg": u2.telegram_user_id,
            "u3_id": u3.id,
            "u3_tg": u3.telegram_user_id,
            "u4_id": u4.id,
            "u4_tg": u4.telegram_user_id,
            "bot_id": bot.id,
            "group_id": grp.id,
            "chat_id": grp.telegram_chat_id,
            "user_ids": all_uids,
        }


@pytest_asyncio.fixture
async def round_emitted_events() -> AsyncIterator[set[str]]:
    emitted: set[str] = set()
    yield emitted


async def test_phase5_full_lifecycle_and_all_18_events(
    db_engine: AsyncEngine,
) -> None:
    """Covers dual eligibility, tie-break, auto/early lock, private+fallback, confirm/decline/timeout,
    child publish failure refund, child unclaimed return, timeout rollback, stranded recovery, and all 18 events."""
    sf = create_session_factory(db_engine)
    envs: list[dict[str, Any]] = []
    emitted_events: set[str] = set()

    async def collect_events(round_id: int) -> list[GiftRoundEvent]:
        async with sf() as s:
            rows = list(
                (
                    await s.execute(
                        select(GiftRoundEvent)
                        .where(GiftRoundEvent.round_id == round_id)
                        .order_by(GiftRoundEvent.id.asc())
                    )
                )
                .scalars()
                .all()
            )
            emitted_events.update(r.event_type for r in rows)
            return rows

    try:
        # ---------- Scenario 1: Dual eligibility + no-staff check + auto-lock + private offer + confirm + child unclaimed ----------
        env1 = await _seed_round_world(sf, tag=1, threshold="50.00", staff_balance="1000.00")
        envs.append(env1)
        publisher = FlakyPublisher()
        notifier = FakeOfferNotifier(succeed=True)
        base_now = datetime(2026, 12, 27, 4, 0, tzinfo=UTC)

        async with sf() as s:
            pt = PointService(s)
            # u1: exact round amount 100.00 -> allowed (threshold=50 < 100, available >= 100)
            await pt.admin_grant_points(
                operator_id=env1["admin_id"], user_id=env1["u1_id"], amount=Decimal("100.00"),
                reason="seed", idempotency_key="p5_s1_u1",
            )
            # u2: 99.99 available + 500.00 frozen -> REJECTED (frozen never counts!)
            await pt.admin_grant_points(
                operator_id=env1["admin_id"], user_id=env1["u2_id"], amount=Decimal("599.99"),
                reason="seed", idempotency_key="p5_s1_u2",
            )
            await pt.freeze_available_points(
                user_id=env1["u2_id"], amount=Decimal("500.00"),
                transaction_type=PointTransactionType.SCHEDULED_PACKET_FREEZE,
                idempotency_key="p5_s1_u2_frz", reason="pre-frozen",
            )
            # u3: 200.00 available -> allowed
            await pt.admin_grant_points(
                operator_id=env1["admin_id"], user_id=env1["u3_id"], amount=Decimal("200.00"),
                reason="seed", idempotency_key="p5_s1_u3",
            )
            # u4: 150.00 available -> allowed
            await pt.admin_grant_points(
                operator_id=env1["admin_id"], user_id=env1["u4_id"], amount=Decimal("150.00"),
                reason="seed", idempotency_key="p5_s1_u4",
            )

            pkt = await PacketService(s, publisher=publisher).create_packet(
                creator_user_id=env1["staff_user_id"],
                group_id=env1["group_id"],
                packet_type=PacketType.NORMAL,
                total_points=Decimal("100.00"),
                total_count=2,
                idempotency_key="p5_s1_pkt1",
                now=base_now,
            )
            assert pkt.status == PacketStatus.ACTIVE
            assert pkt.funding_source_type == FundingSourceType.STAFF_FUND_ACCOUNT
            rnd1 = await RoundService(s).get_round_by_packet_id(pkt.id)
            assert rnd1 is not None
            assert rnd1.round_status == RoundStatus.ACTIVE
            assert rnd1.next_round_status == NextRoundStatus.NOT_AVAILABLE

            # Ensure ROUND_EXPIRE (NOT PACKET_EXPIRE) was enqueued
            t_round = (
                await s.execute(
                    select(ScheduledTask).where(
                        ScheduledTask.reference_id == rnd1.id,
                        ScheduledTask.task_type == ScheduledTaskType.ROUND_EXPIRE.value,
                    )
                )
            ).scalar_one_or_none()
            t_pkt = (
                await s.execute(
                    select(ScheduledTask).where(
                        ScheduledTask.reference_id == pkt.id,
                        ScheduledTask.task_type == ScheduledTaskType.PACKET_EXPIRE.value,
                    )
                )
            ).scalar_one_or_none()
            assert t_round is not None
            assert t_pkt is None

            # u2 rejected (99.99 available, 500 frozen)
            with pytest.raises(InsufficientBalanceError):
                await ClaimService(s, publisher=publisher, offer_notifier=notifier).claim_packet(
                    packet_id=pkt.id, claimer_user_id=env1["u2_id"], idempotency_key="p5_s1_c_u2", now=base_now
                )

            # u1 claims (share 1, FROZEN)
            c1 = await ClaimService(s, publisher=publisher, offer_notifier=notifier).claim_packet(
                packet_id=pkt.id, claimer_user_id=env1["u1_id"], idempotency_key="p5_s1_c_u1", now=base_now + timedelta(seconds=1)
            )
            assert c1.claim_status == ClaimStatus.FROZEN
            u1_acc = await pt.get_account_summary(env1["u1_id"])
            assert u1_acc.available_balance == Decimal("100.00")
            assert u1_acc.frozen_balance == c1.claim_points

            # Rename u1 after claim -> historical snapshot stays 张三
            u1_row = await s.get(User, env1["u1_id"])
            assert u1_row is not None
            u1_row.first_name = "改名张三"
            await s.commit()

            # u3 claims (share 2, ALL_CLAIMED -> auto-locks, releases frozen, creates result, sends PRIVATE_CHAT offer)
            c2 = await ClaimService(s, publisher=publisher, offer_notifier=notifier).claim_packet(
                packet_id=pkt.id, claimer_user_id=env1["u3_id"], idempotency_key="p5_s1_c_u3", now=base_now + timedelta(seconds=2)
            )
            assert c1.claim_points + c2.claim_points == Decimal("100.00")

            # Post-lock claim rejected
            with pytest.raises(ConflictError):
                await ClaimService(s, publisher=publisher, offer_notifier=notifier).claim_packet(
                    packet_id=pkt.id, claimer_user_id=env1["u4_id"], idempotency_key="p5_s1_c_u4", now=base_now + timedelta(seconds=3)
                )

            rnd1_after = await RoundService(s).get_round(rnd1.id)
            assert rnd1_after.round_status == RoundStatus.SUCCESS
            assert rnd1_after.next_round_status == NextRoundStatus.OFFERED
            assert rnd1_after.lock_trigger_type == LockTriggerType.ALL_CLAIMED
            assert rnd1_after.next_round_offer_channel == NextRoundOfferChannel.PRIVATE_CHAT
            assert len(notifier.sent) == 1

            # Tie-break expected winner: highest claim_points, then earliest claimed_at (u1 before u3)
            expected_best_uid = env1["u1_id"] if c1.claim_points >= c2.claim_points else env1["u3_id"]
            assert rnd1_after.best_user_id == expected_best_uid
            if expected_best_uid == env1["u1_id"]:
                assert "张三" in (rnd1_after.best_display_text or "")
                assert "改名张三" not in (rnd1_after.best_display_text or "")

            # Both users' frozen claims released to their own available_balance
            assert (await pt.get_account_summary(env1["u1_id"])).frozen_balance == Decimal("0.00")
            assert (await pt.get_account_summary(env1["u1_id"])).available_balance == Decimal("100.00") + c1.claim_points
            assert (await pt.get_account_summary(env1["u3_id"])).frozen_balance == Decimal("0.00")
            assert (await pt.get_account_summary(env1["u3_id"])).available_balance == Decimal("200.00") + c2.claim_points

            # Verify GiftRoundResult created
            gr_res = (
                await s.execute(select(GiftRoundResult).where(GiftRoundResult.round_id == rnd1.id))
            ).scalar_one()
            assert gr_res.best_user_id == expected_best_uid

            # Tampering next round amount rejected
            with pytest.raises(ValidationError):
                await RoundService(s, publisher=publisher, offer_notifier=notifier).confirm_next_round(
                    round_id=rnd1.id,
                    actor_user_id=expected_best_uid,
                    requested_amount=Decimal("50.00"),
                    idempotency_key="p5_s1_tamper",
                    now=base_now + timedelta(seconds=10),
                )

            # Confirm next round with fixed amount -> deducts best_user personal available_balance
            best_avail_before = (await pt.get_account_summary(expected_best_uid)).available_balance
            conf = await RoundService(s, publisher=publisher, offer_notifier=notifier).confirm_next_round(
                round_id=rnd1.id,
                actor_user_id=expected_best_uid,
                requested_amount=Decimal("100.00"),
                total_count=3,
                idempotency_key="p5_s1_confirm",
                auto_publish=True,
                now=base_now + timedelta(seconds=15),
            )
            assert conf.parent_round.round_status == RoundStatus.COMPLETED
            assert conf.parent_round.next_round_status == NextRoundStatus.CREATED
            assert conf.parent_round.next_round_id == conf.next_round.id
            assert conf.next_round.parent_round_id == rnd1.id
            assert conf.next_round.total_amount == Decimal("100.00")
            assert conf.next_round.round_status == RoundStatus.ACTIVE
            assert (await pt.get_account_summary(expected_best_uid)).available_balance == best_avail_before - Decimal("100.00")

            # Duplicate confirm is idempotent
            conf_dup = await RoundService(s, publisher=publisher, offer_notifier=notifier).confirm_next_round(
                round_id=rnd1.id,
                actor_user_id=expected_best_uid,
                idempotency_key="p5_s1_confirm",
                now=base_now + timedelta(seconds=16),
            )
            assert conf_dup.is_duplicate is True
            assert conf_dup.next_round.id == conf.next_round.id

            # Early-lock child round after 1 claim -> unclaimed returns to staff_fund_accounts!
            staff_fund_before = (
                await s.execute(select(StaffFundAccount).where(StaffFundAccount.staff_id == env1["staff_id"]))
            ).scalar_one().available_balance
            cc1 = await ClaimService(s, publisher=publisher, offer_notifier=notifier).claim_packet(
                packet_id=conf.packet.id, claimer_user_id=env1["u4_id"],
                idempotency_key="p5_s1_child_c1", now=base_now + timedelta(seconds=20),
            )
            child_locked = await RoundService(s, publisher=publisher, offer_notifier=notifier).early_lock_round(
                round_id=conf.next_round.id,
                actor_user_id=expected_best_uid,
                now=base_now + timedelta(seconds=25),
            )
            assert child_locked.lock_trigger_type == LockTriggerType.CREATOR_EARLY_LOCK
            unclaimed_child = Decimal("100.00") - cc1.claim_points
            s.expire_all()
            staff_fund_after = (
                await s.execute(select(StaffFundAccount).where(StaffFundAccount.staff_id == env1["staff_id"]))
            ).scalar_one().available_balance
            assert staff_fund_after == staff_fund_before + unclaimed_child

            # Verify child decline works cleanly
            dec = await RoundService(s).decline_next_round(
                round_id=conf.next_round.id, actor_user_id=env1["u4_id"], is_timeout=False, now=base_now + timedelta(seconds=30),
            )
            assert dec.round_status == RoundStatus.COMPLETED
            assert dec.next_round_status == NextRoundStatus.DECLINED

        ev1 = await collect_events(rnd1.id)
        await collect_events(conf.next_round.id)
        assert any(e.event_type == RoundEventType.ROUND_CREATED.value and e.staff_fund_record_id is not None for e in ev1)
        assert any(e.event_type == RoundEventType.CLAIM_FROZEN.value and e.point_transaction_id is not None for e in ev1)
        assert any(e.event_type == RoundEventType.CLAIM_RELEASED.value and e.point_transaction_id is not None for e in ev1)

        # ---------- Scenario 2: Strict static threshold (> 120.00) + 0-claim/unauthorized early lock + admin lock + GROUP_FALLBACK + offer timeout ----------
        env2 = await _seed_round_world(sf, tag=2, threshold="120.00", staff_balance="500.00")
        envs.append(env2)
        pub2 = FlakyPublisher()
        noti2 = FakeOfferNotifier(succeed=False)  # Forces GROUP_FALLBACK!
        async with sf() as s:
            pt = PointService(s)
            await pt.admin_grant_points(operator_id=env2["admin_id"], user_id=env2["u1_id"], amount=Decimal("120.00"), reason="eq", idempotency_key="p5_s2_u1")
            await pt.admin_grant_points(operator_id=env2["admin_id"], user_id=env2["u2_id"], amount=Decimal("120.01"), reason="gt", idempotency_key="p5_s2_u2")
            pkt2 = await PacketService(s, publisher=pub2).create_packet(
                creator_user_id=env2["staff_user_id"], group_id=env2["group_id"],
                packet_type=PacketType.NORMAL, total_points=Decimal("100.00"), total_count=3,
                idempotency_key="p5_s2_pkt", now=base_now,
            )
            rnd2 = await RoundService(s).get_round_by_packet_id(pkt2.id)
            assert rnd2 is not None

            # 0-claim early lock forbidden
            with pytest.raises(ValidationError):
                await RoundService(s).early_lock_round(round_id=rnd2.id, actor_user_id=env2["admin_id"], now=base_now)

            # Static threshold=120.00 requires strict > 120.00 (120.00 rejected, 120.01 allowed)
            with pytest.raises(InsufficientBalanceError):
                await ClaimService(s, publisher=pub2, offer_notifier=noti2).claim_packet(
                    packet_id=pkt2.id, claimer_user_id=env2["u1_id"], idempotency_key="p5_s2_c1", now=base_now
                )
            await ClaimService(s, publisher=pub2, offer_notifier=noti2).claim_packet(
                packet_id=pkt2.id, claimer_user_id=env2["u2_id"], idempotency_key="p5_s2_c2", now=base_now
            )

            # Non-creator without ROUND_MANAGE rejected
            with pytest.raises(PermissionDeniedError):
                await RoundService(s).early_lock_round(round_id=rnd2.id, actor_user_id=env2["u1_id"], now=base_now)

            # Admin early lock triggers GROUP_FALLBACK
            locked2 = await RoundService(s, publisher=pub2, offer_notifier=noti2).early_lock_round(
                round_id=rnd2.id, actor_user_id=env2["admin_id"], now=base_now + timedelta(seconds=5),
            )
            assert locked2.lock_trigger_type == LockTriggerType.ADMIN_EARLY_LOCK
            assert locked2.next_round_offer_channel == NextRoundOfferChannel.GROUP_FALLBACK

            # Non-best user cannot confirm or decline GROUP_FALLBACK button
            with pytest.raises(PermissionDeniedError):
                await RoundService(s).confirm_next_round(
                    round_id=rnd2.id, actor_user_id=env2["u1_id"], idempotency_key="p5_s2_bad_conf", now=base_now + timedelta(seconds=10)
                )
            with pytest.raises(PermissionDeniedError):
                await RoundService(s).decline_next_round(
                    round_id=rnd2.id, actor_user_id=env2["u1_id"], is_timeout=False, now=base_now + timedelta(seconds=10)
                )

        # Trigger 10-min offer timeout via RoundTaskProcessor
        rtp2 = RoundTaskProcessor(session_factory=sf, publisher=pub2, offer_notifier=noti2)
        summary2 = await rtp2.process_due_tasks(now=base_now + timedelta(minutes=11))
        assert summary2["completed"] >= 1
        async with sf() as s:
            r2_final = await RoundService(s).get_round(rnd2.id)
            assert r2_final.round_status == RoundStatus.COMPLETED
            assert r2_final.next_round_status == NextRoundStatus.DECLINED
        await collect_events(rnd2.id)

        # ---------- Scenario 3: Child publish fails 3 retries (2s/5s/10s) -> NEXT_ROUND_FAILED + full refund to best_user ----------
        env3 = await _seed_round_world(sf, tag=3, threshold="0.00", staff_balance="500.00")
        envs.append(env3)
        pub3_ok = FlakyPublisher(fail_times=0)
        noti3 = FakeOfferNotifier(succeed=True)
        async with sf() as s:
            pt = PointService(s)
            await pt.admin_grant_points(operator_id=env3["admin_id"], user_id=env3["u1_id"], amount=Decimal("200.00"), reason="seed", idempotency_key="p5_s3_u1")
            pkt3 = await PacketService(s, publisher=pub3_ok).create_packet(
                creator_user_id=env3["staff_user_id"], group_id=env3["group_id"],
                packet_type=PacketType.NORMAL, total_points=Decimal("100.00"), total_count=1,
                idempotency_key="p5_s3_pkt", now=base_now,
            )
            rnd3 = await RoundService(s).get_round_by_packet_id(pkt3.id)
            assert rnd3 is not None
            await ClaimService(s, publisher=pub3_ok, offer_notifier=noti3).claim_packet(
                packet_id=pkt3.id, claimer_user_id=env3["u1_id"], idempotency_key="p5_s3_c1", now=base_now
            )
            bal_before_confirm = (await pt.get_account_summary(env3["u1_id"])).available_balance
            assert bal_before_confirm == Decimal("300.00")

        # Always-failing publisher for child round
        pub3_fail = FlakyPublisher(fail_times=10)
        async with sf() as s:
            conf3 = await RoundService(s, publisher=pub3_fail, offer_notifier=noti3).confirm_next_round(
                round_id=rnd3.id, actor_user_id=env3["u1_id"], idempotency_key="p5_s3_conf", auto_publish=True, now=base_now,
            )
            assert conf3.packet.status == PacketStatus.PUBLISHING
            child3_pkt_id = conf3.packet.id
            child3_rnd_id = conf3.next_round.id

        ptp3 = PacketTaskProcessor(session_factory=sf, publisher=pub3_fail)
        # Retry 1 (+2s), Retry 2 (+5s), Retry 3 (+10s) -> exhausted refund
        await ptp3.process_due_tasks(now=base_now + timedelta(seconds=3))
        await ptp3.process_due_tasks(now=base_now + timedelta(seconds=9))
        await ptp3.process_due_tasks(now=base_now + timedelta(seconds=20))
        async with sf() as s:
            r3_final = await RoundService(s).get_round(rnd3.id)
            c3_final = await RoundService(s).get_round(child3_rnd_id)
            p3_final = await PacketService(s).get_packet(child3_pkt_id)
            assert r3_final.round_status == RoundStatus.COMPLETED
            assert r3_final.next_round_status == NextRoundStatus.FAILED
            assert r3_final.next_round_id is None
            assert c3_final.round_status == RoundStatus.REFUNDED
            assert p3_final.status == PacketStatus.PUBLISH_FAILED
            # Full refund returned to best_user's personal available_balance!
            assert (await PointService(s).get_account_summary(env3["u1_id"])).available_balance == Decimal("300.00")
        ev3 = await collect_events(rnd3.id)
        assert any(e.event_type == RoundEventType.NEXT_ROUND_FAILED.value and e.point_transaction_id is not None for e in ev3)

        # ---------- Scenario 4: Timeout rollback (EXPIRED -> ROLLBACK -> REFUNDED; frozen to users NEVER staff) + recovery ----------
        env4 = await _seed_round_world(sf, tag=4, threshold="0.00", staff_balance="500.00")
        envs.append(env4)
        pub4 = FlakyPublisher()
        async with sf() as s:
            pt = PointService(s)
            await pt.admin_grant_points(operator_id=env4["admin_id"], user_id=env4["u1_id"], amount=Decimal("100.00"), reason="seed", idempotency_key="p5_s4_u1")
            pkt4 = await PacketService(s, publisher=pub4).create_packet(
                creator_user_id=env4["staff_user_id"], group_id=env4["group_id"],
                packet_type=PacketType.NORMAL, total_points=Decimal("100.00"), total_count=3,
                idempotency_key="p5_s4_pkt", now=base_now,
            )
            rnd4 = await RoundService(s).get_round_by_packet_id(pkt4.id)
            assert rnd4 is not None
            c4 = await ClaimService(s, publisher=pub4).claim_packet(
                packet_id=pkt4.id, claimer_user_id=env4["u1_id"], idempotency_key="p5_s4_c1", now=base_now
            )
            staff_bal_after_create = (
                await s.execute(select(StaffFundAccount).where(StaffFundAccount.staff_id == env4["staff_id"]))
            ).scalar_one().available_balance
            assert staff_bal_after_create == Decimal("400.00")

        rtp4 = RoundTaskProcessor(session_factory=sf, publisher=pub4)
        await rtp4.process_due_tasks(now=base_now + timedelta(minutes=11))
        async with sf() as s:
            r4 = await RoundService(s).get_round(rnd4.id)
            assert r4.round_status == RoundStatus.REFUNDED
            assert r4.next_round_status == NextRoundStatus.NOT_AVAILABLE
            # Zero GiftRoundResult
            assert (
                await s.execute(select(GiftRoundResult).where(GiftRoundResult.round_id == rnd4.id))
            ).scalar_one_or_none() is None
            # User frozen claim refunded back to u1 available_balance (NOT staff!)
            u1_s4 = await PointService(s).get_account_summary(env4["u1_id"])
            assert u1_s4.available_balance == Decimal("100.00") + c4.claim_points
            assert u1_s4.frozen_balance == Decimal("0.00")
            # Claim row marked REFUNDED
            claim4 = await s.get(RedPacketClaim, c4.claim_id)
            assert claim4 is not None and claim4.claim_status == ClaimStatus.REFUNDED.value
            # Staff fund ONLY received unclaimed portion (NOT user's frozen claim!)
            staff_bal_final = (
                await s.execute(select(StaffFundAccount).where(StaffFundAccount.staff_id == env4["staff_id"]))
            ).scalar_one().available_balance
            assert staff_bal_final == Decimal("400.00") + (Decimal("100.00") - c4.claim_points)
            # Re-running expire is idempotent no-op
            dup_exp = await RoundService(s).expire_round(rnd4.id, now=base_now + timedelta(minutes=12))
            assert dup_exp.is_duplicate is True

        ev4 = await collect_events(rnd4.id)
        assert any(e.event_type == RoundEventType.CLAIM_REFUNDED.value and e.point_transaction_id is not None for e in ev4)
        assert any(e.event_type == RoundEventType.UNCLAIMED_BALANCE_RETURNED.value and e.staff_fund_record_id is not None for e in ev4)

        # Stranded round recovery test: simulate crash at BEST_LOCKED
        async with sf() as s:
            pkt5 = await PacketService(s, publisher=pub4).create_packet(
                creator_user_id=env4["staff_user_id"], group_id=env4["group_id"],
                packet_type=PacketType.NORMAL, total_points=Decimal("50.00"), total_count=2,
                idempotency_key="p5_s4_pkt5", now=base_now,
            )
            rnd5 = await RoundService(s).get_round_by_packet_id(pkt5.id)
            assert rnd5 is not None
            await ClaimService(s, publisher=pub4).claim_packet(
                packet_id=pkt5.id, claimer_user_id=env4["u1_id"], idempotency_key="p5_s4_pkt5_c1", now=base_now
            )
            # Force stranded BEST_LOCKED state
            r5_row = await s.get(GiftRound, rnd5.id)
            assert r5_row is not None
            r5_row.round_status = RoundStatus.BEST_LOCKED.value
            r5_row.lock_trigger_type = LockTriggerType.CREATOR_EARLY_LOCK.value
            await s.commit()

        rec_summary = await rtp4.recover_stranded_rounds(now=base_now + timedelta(seconds=30))
        assert rec_summary["found"] >= 1
        assert rec_summary["recovered"] >= 1
        async with sf() as s:
            r5_after = await RoundService(s).get_round(rnd5.id)
            assert r5_after.round_status == RoundStatus.SUCCESS
            assert r5_after.next_round_status == NextRoundStatus.OFFERED

        # ---------- Scenario 5: Deterministic tie-break (claim_points DESC, claimed_at ASC, id ASC) ----------
        async with sf() as s:
            tb_pkt = RedPacket(
                packet_no="PKT-TB-P5",
                idempotency_key="pkt-tb-p5",
                group_id=env4["group_id"],
                bot_id=env4["bot_id"],
                telegram_chat_id=env4["chat_id"],
                creator_user_id=env4["staff_user_id"],
                packet_type=PacketType.NORMAL.value,
                funding_source_type=FundingSourceType.STAFF_FUND_ACCOUNT.value,
                funding_source_id=1,
                total_points=Decimal("60.00"),
                total_count=3,
                claimed_points=Decimal("60.00"),
                claimed_count=3,
                status=PacketStatus.ACTIVE.value,
                config_snapshot={"participation_balance_threshold": "0.00", "expire_minutes": 10},
                expires_at=base_now + timedelta(minutes=10),
            )
            s.add(tb_pkt)
            await s.flush()
            tb_rnd = GiftRound(
                round_no="RND-TB-P5",
                packet_id=tb_pkt.id,
                group_id=env4["group_id"],
                staff_id=env4["staff_id"],
                funding_source_type=FundingSourceType.STAFF_FUND_ACCOUNT.value,
                funding_source_id=1,
                total_amount=Decimal("60.00"),
                round_status=RoundStatus.ACTIVE.value,
                next_round_status=NextRoundStatus.NOT_AVAILABLE.value,
                started_at=base_now,
                expires_at=base_now + timedelta(minutes=10),
            )
            s.add(tb_rnd)
            await s.flush()
            # c_late has equal points but later timestamp; c_tie_first and c_tie_second share exact timestamp
            c_late = RedPacketClaim(
                packet_id=tb_pkt.id, round_id=tb_rnd.id, user_id=env4["u1_id"],
                first_name_snapshot="晚领", claim_points=Decimal("20.00"),
                claim_status=ClaimStatus.FROZEN.value, idempotency_key="tb_c_late",
                claimed_at=base_now + timedelta(seconds=5),
            )
            c_tie_first = RedPacketClaim(
                packet_id=tb_pkt.id, round_id=tb_rnd.id, user_id=env4["u2_id"],
                first_name_snapshot="先同", claim_points=Decimal("20.00"),
                claim_status=ClaimStatus.FROZEN.value, idempotency_key="tb_c_first",
                claimed_at=base_now + timedelta(seconds=1),
            )
            c_tie_second = RedPacketClaim(
                packet_id=tb_pkt.id, round_id=tb_rnd.id, user_id=env4["u3_id"],
                first_name_snapshot="后同", claim_points=Decimal("20.00"),
                claim_status=ClaimStatus.FROZEN.value, idempotency_key="tb_c_second",
                claimed_at=base_now + timedelta(seconds=1),
            )
            s.add(c_late)
            await s.flush()
            s.add(c_tie_first)
            await s.flush()
            s.add(c_tie_second)
            await s.flush()
            await s.commit()

            assert c_tie_first.id < c_tie_second.id
            tb_best = await RoundService(s).get_best_candidate(tb_rnd.id)
            assert tb_best.best_claim_id == c_tie_first.id
            assert "先同" in (tb_best.best_user_public_display or "")

        # ---------- Final assertion: ALL 18 RoundEventType values emitted ----------
        expected_18 = {e.value for e in RoundEventType}
        missing = expected_18 - emitted_events
        assert not missing, f"Missing RoundEventType events: {missing}"

    finally:
        for e in envs:
            await _cleanup_env(
                sf,
                group_ids=[e["group_id"]],
                bot_ids=[e["bot_id"]],
                user_ids=e["user_ids"],
                staff_ids=[e["staff_id"]],
            )


async def test_phase5_rest_api_and_bot_webhook_flows(
    db_engine: AsyncEngine,
    redis_client: Redis,
) -> None:
    sf = create_session_factory(db_engine)
    test_settings = Settings(
        api_secret_key="phase5-api-key",
        token_encryption_key=generate_encryption_key(),
        bot_run_mode="webhook",
        bot_autostart=False,
        task_worker_enabled=False,
        webhook_base_url="https://example.com",
    )
    app = create_app(test_settings)
    app.state.settings = test_settings
    app.state.db_engine = db_engine
    app.state.session_factory = sf
    app.state.redis_client = redis_client

    mgmt_token = "9700101:AAFakeMgmtP5_0000000000000000000001"
    usr_token = "9700102:AAFakeUserP5_0000000000000000000002"
    grp_token = "9700103:AAFakeGrpP5_00000000000000000000003"
    mgmt_session = RecordingBotSession()
    usr_session = RecordingBotSession()
    grp_session = RecordingBotSession()
    sessions_map = {
        mgmt_token: mgmt_session,
        usr_token: usr_session,
        grp_token: grp_session,
    }
    verifier = FakeVerifier(
        {
            mgmt_token: TelegramBotIdentity(9700101, "MgmtBotP5", "mgmt_bot_p5"),
            usr_token: TelegramBotIdentity(9700102, "UsrBotP5", "usr_bot_p5"),
            grp_token: TelegramBotIdentity(9700103, "GrpBotP5", "grp_bot_p5"),
        }
    )
    cipher = TokenCipher(test_settings.token_encryption_key)
    bot_manager = BotManager(
        session_factory=sf,
        token_cipher=cipher,
        redis_client=redis_client,
        run_mode="webhook",
        webhook_base_url="https://example.com",
        token_verifier=verifier,
        bot_factory=lambda token: Bot(token=token, session=sessions_map[token]),
    )
    app.state.token_cipher = cipher
    app.state.token_verifier = verifier
    app.state.bot_manager = bot_manager

    headers = {"X-API-Key": "phase5-api-key"}
    created_bot_ids: list[int] = []
    created_group_ids: list[int] = []
    user_ids: list[int] = []
    staff_ids: list[int] = []
    try:
        async with sf() as s:
            admin = User(telegram_user_id=9700001, first_name="AdminP5")
            staff_u = User(telegram_user_id=9700002, first_name="StaffP5")
            player = User(telegram_user_id=9700003, first_name="PlayerP5")
            s.add_all([admin, staff_u, player])
            await s.flush()
            user_ids = [admin.id, staff_u.id, player.id]
            s.add_all([PointAccount(user_id=uid) for uid in user_ids])
            s.add(AdminUser(user_id=admin.id, admin_role=AdminRole.SUPER_ADMIN.value))
            staff = StaffMember(user_id=staff_u.id)
            s.add(staff)
            await s.flush()
            staff_ids = [staff.id]
            await s.commit()
            ps_seed = PermissionService(s)
            await ps_seed.set_admin_permission(
                permission_code=AdminPermissionCode.POINT_GRANT,
                effect=PermissionEffect.ALLOW,
                user_id=admin.id,
                operator_id=admin.id,
            )
            await ps_seed.set_admin_permission(
                permission_code=AdminPermissionCode.POINT_DEDUCT,
                effect=PermissionEffect.ALLOW,
                user_id=admin.id,
                operator_id=admin.id,
            )
            await StaffFundService(s).allocate_funds(
                staff_id=staff.id, operator_id=admin.id, amount=Decimal("500.00"),
                idempotency_key="p5_api_staff_seed", reason="seed",
            )
            await PointService(s).admin_grant_points(
                operator_id=admin.id, user_id=player.id, amount=Decimal("300.00"),
                reason="seed", idempotency_key="p5_api_player_seed",
            )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Missing API key -> 401
            assert (await client.get("/api/v1/rounds")).status_code == 401

            # Register & start 3 bots
            r_mgmt = await client.post(
                "/api/v1/bots", headers={**headers, "X-Operator-User-Id": str(admin.id)},
                json={"token": mgmt_token, "bot_type": "MANAGEMENT"},
            )
            r_usr = await client.post(
                "/api/v1/bots", headers={**headers, "X-Operator-User-Id": str(admin.id)},
                json={"token": usr_token, "bot_type": "USER_SERVICE"},
            )
            r_grp = await client.post(
                "/api/v1/bots", headers={**headers, "X-Operator-User-Id": str(admin.id)},
                json={"token": grp_token, "bot_type": "GROUP_INTERACTION"},
            )
            assert r_mgmt.status_code == 201 and r_usr.status_code == 201 and r_grp.status_code == 201
            mgmt_id, usr_id, grp_bot_id = r_mgmt.json()["id"], r_usr.json()["id"], r_grp.json()["id"]
            created_bot_ids = [mgmt_id, usr_id, grp_bot_id]
            for bid in created_bot_ids:
                assert (await client.post(f"/api/v1/bots/{bid}/start", headers={**headers, "X-Operator-User-Id": str(admin.id)})).status_code == 200

            # Create group bound to grp_bot_id with enable_gift_round=True
            rg = await client.post(
                "/api/v1/groups", headers={**headers, "X-Operator-User-Id": str(admin.id)},
                json={"telegram_chat_id": -100970010, "group_name": "P5ApiGroup", "interaction_bot_id": grp_bot_id},
            )
            assert rg.status_code == 201
            group_id = rg.json()["id"]
            created_group_ids = [group_id]

            async with sf() as s:
                s.add(
                    BotAssignment(
                        bot_id=grp_bot_id,
                        staff_id=staff.id,
                        assignment_role=AssignmentRole.PRIMARY.value,
                    )
                )
                await s.commit()
                await GroupService(s).update_group_config(
                    group_id=group_id,
                    payload=GroupConfigUpdateRequest(enable_gift_round=True, participation_balance_threshold=Decimal("0.00")),
                    operator_id=admin.id,
                )
                ps = PermissionService(s)
                await ps.set_group_permission(
                    group_id=group_id, permission_code=GroupPermissionCode.PACKET_CREATE,
                    effect=PermissionEffect.ALLOW, role_name=GroupRoleName.STAFF, operator_id=admin.id,
                )
                await ps.set_group_permission(
                    group_id=group_id, permission_code=GroupPermissionCode.ROUND_MANAGE,
                    effect=PermissionEffect.ALLOW, role_name=GroupRoleName.ADMIN, operator_id=admin.id,
                )

            # Create gift round packet via REST API (auto-publishes via real BotManager!)
            rp = await client.post(
                "/api/v1/packets",
                headers={**headers, "X-Telegram-User-Id": str(staff_u.telegram_user_id), "X-Idempotency-Key": "p5_api_pkt_1"},
                json={"group_id": group_id, "packet_type": "NORMAL", "total_points": "100.00", "total_count": 2},
            )
            assert rp.status_code == 201
            pkt_id = rp.json()["id"]

            # List & inspect via /api/v1/rounds
            r_list = await client.get("/api/v1/rounds", headers=headers, params={"group_id": group_id})
            assert r_list.status_code == 200 and r_list.json()["total"] == 1
            round_id = r_list.json()["items"][0]["id"]

            # Claim via Group Interaction Bot webhook
            grp_secret = bot_manager._instances[grp_bot_id].webhook_secret
            await client.post(
                f"/webhooks/telegram/{grp_bot_id}",
                headers={"X-Telegram-Bot-Api-Secret-Token": grp_secret},
                json={
                    "update_id": 1,
                    "callback_query": {
                        "id": "cb_claim_p5",
                        "from": {"id": player.telegram_user_id, "is_bot": False, "first_name": "PlayerP5"},
                        "chat_instance": "ci1",
                        "data": f"grp:pkt:claim:{pkt_id}",
                        "message": {"message_id": 1, "date": 1735266000, "chat": {"id": -100970010, "type": "supergroup"}, "text": "card"},
                    },
                },
            )
            assert any("暂冻结" in (a.text or "") for a in grp_session.answers)

            # View progress via Group Bot -> shows candidate & [提前锁定]
            await client.post(
                f"/webhooks/telegram/{grp_bot_id}",
                headers={"X-Telegram-Bot-Api-Secret-Token": grp_secret},
                json={
                    "update_id": 2,
                    "callback_query": {
                        "id": "cb_prog_p5",
                        "from": {"id": player.telegram_user_id, "is_bot": False, "first_name": "PlayerP5"},
                        "chat_instance": "ci1",
                        "data": f"grp:pkt:progress:{pkt_id}",
                        "message": {"message_id": 1, "date": 1735266000, "chat": {"id": -100970010, "type": "supergroup"}, "text": "card"},
                    },
                },
            )
            assert any("礼包轮次" in (m.text or "") for m in grp_session.sent_messages)

            # Best candidate REST endpoint
            r_best = await client.get(f"/api/v1/rounds/{round_id}/best-candidate", headers=headers)
            assert r_best.status_code == 200
            assert r_best.json()["candidate_state"] == "BEST_CANDIDATE"
            assert str(player.telegram_user_id) not in r_best.json()["display_text"]

            # Management Bot view rounds & early lock
            mgmt_secret = bot_manager._instances[mgmt_id].webhook_secret
            await client.post(
                f"/webhooks/telegram/{mgmt_id}",
                headers={"X-Telegram-Bot-Api-Secret-Token": mgmt_secret},
                json={
                    "update_id": 10,
                    "callback_query": {
                        "id": "cb_mgmt_rounds",
                        "from": {"id": admin.telegram_user_id, "is_bot": False, "first_name": "AdminP5"},
                        "chat_instance": "ci2",
                        "data": "mgmt:rounds:list:1",
                        "message": {"message_id": 10, "date": 1735266000, "chat": {"id": admin.telegram_user_id, "type": "private"}, "text": "menu"},
                    },
                },
            )
            assert any("礼包轮次列表" in (m.text or "") for m in mgmt_session.sent_messages)

            await client.post(
                f"/webhooks/telegram/{mgmt_id}",
                headers={"X-Telegram-Bot-Api-Secret-Token": mgmt_secret},
                json={
                    "update_id": 11,
                    "callback_query": {
                        "id": "cb_mgmt_lock",
                        "from": {"id": admin.telegram_user_id, "is_bot": False, "first_name": "AdminP5"},
                        "chat_instance": "ci2",
                        "data": f"mgmt:round:lock:{round_id}",
                        "message": {"message_id": 11, "date": 1735266000, "chat": {"id": admin.telegram_user_id, "type": "private"}, "text": "detail"},
                    },
                },
            )
            assert any("已提前锁定并结算" in (m.text or "") for m in mgmt_session.sent_messages)
            assert any(
                "是否愿意自愿创建下一轮积分礼包" in (m.text or "")
                for m in usr_session.sent_messages
            )

            # Confirm next round via User Service Bot private offer button
            usr_secret = bot_manager._instances[usr_id].webhook_secret
            await client.post(
                f"/webhooks/telegram/{usr_id}",
                headers={"X-Telegram-Bot-Api-Secret-Token": usr_secret},
                json={
                    "update_id": 20,
                    "callback_query": {
                        "id": "cb_usr_confirm",
                        "from": {"id": player.telegram_user_id, "is_bot": False, "first_name": "PlayerP5"},
                        "chat_instance": "ci3",
                        "data": f"rnd:next:confirm:{round_id}",
                        "message": {"message_id": 20, "date": 1735266000, "chat": {"id": player.telegram_user_id, "type": "private"}, "text": "offer"},
                    },
                },
            )
            assert any("已确认创建下一轮礼包" in (m.text or "") for m in usr_session.sent_messages)

            # Verify events endpoint and parent COMPLETED/CREATED
            r_det = await client.get(f"/api/v1/rounds/{round_id}", headers=headers)
            assert r_det.json()["round_status"] == "COMPLETED"
            assert r_det.json()["next_round_status"] == "CREATED"
            r_ev = await client.get(f"/api/v1/rounds/{round_id}/events", headers=headers)
            assert r_ev.status_code == 200 and r_ev.json()["total"] >= 8
    finally:
        await bot_manager.shutdown_all()
        await _cleanup_env(
            sf,
            group_ids=created_group_ids,
            bot_ids=created_bot_ids,
            user_ids=user_ids,
            staff_ids=staff_ids,
        )
