"""Multi-Bot runtime isolation, middleware guard, and webhook security tests."""

from collections.abc import AsyncGenerator
from typing import Any

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, DeleteWebhook, SendMessage, SetWebhook, TelegramMethod
from aiogram.methods.base import TelegramType
import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.bots.manager import BotManager
from app.core.exceptions import PermissionDeniedError
from app.core.security import TokenCipher, generate_encryption_key
from app.models import AdminUser, TelegramBot, TelegramGroup, User
from app.models.enums import AdminRole, BotRuntimeStatus, BotType


class RecordingSession(BaseSession):
    """Offline aiogram session recording outgoing Telegram API calls without network I/O."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []
        self.closed: bool = False

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,
    ) -> Any:
        self.calls.append(method)
        if isinstance(method, (SetWebhook, DeleteWebhook, AnswerCallbackQuery)):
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
        self.closed = True


def _make_message_update(
    *,
    update_id: int,
    chat_id: int,
    chat_type: str,
    user_id: int,
    text: str,
) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": 1735266000,
            "chat": {"id": chat_id, "type": chat_type, "title": f"Chat {chat_id}"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
            "text": text,
            "entities": [{"offset": 0, "length": len(text.split()[0]), "type": "bot_command"}]
            if text.startswith("/")
            else [],
        },
    }


def _make_callback_update(
    *,
    update_id: int,
    callback_id: str,
    chat_id: int,
    chat_type: str,
    user_id: int,
    data: str,
) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": callback_id,
            "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
            "chat_instance": f"ci_{chat_id}",
            "data": data,
            "message": {
                "message_id": update_id,
                "date": 1735266000,
                "chat": {"id": chat_id, "type": chat_type, "title": f"Chat {chat_id}"},
                "text": "menu",
            },
        },
    }


async def test_four_bots_concurrent_isolation_guards_and_stop(
    db_engine: AsyncEngine,
    redis_client: Redis,
) -> None:
    cipher = TokenCipher(generate_encryption_key())
    sessions_by_token: dict[str, RecordingSession] = {}

    def bot_factory(plaintext_token: str) -> Bot:
        rec = RecordingSession()
        sessions_by_token[plaintext_token] = rec
        return Bot(token=plaintext_token, session=rec)

    async with db_engine.connect() as conn:
        outer_tx = await conn.begin()
        session_factory = async_sessionmaker(
            bind=conn,
            class_=AsyncSession,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        try:
            async with session_factory() as s:
                admin_user = User(telegram_user_id=700001, first_name="Admin")
                normal_user = User(telegram_user_id=700002, first_name="Member")
                s.add_all([admin_user, normal_user])
                await s.flush()
                s.add(AdminUser(user_id=admin_user.id, admin_role=AdminRole.SUPER_ADMIN.value))

                t_mgmt = "100001:AAFakeMgmtToken_0000000000000000001"
                t_user = "100002:AAFakeUserToken_0000000000000000002"
                t_grp_a = "100003:AAFakeGrpAToken_0000000000000000003"
                t_grp_b = "100004:AAFakeGrpBToken_0000000000000000004"

                mgmt_bot = TelegramBot(
                    telegram_bot_id=100001,
                    bot_name="Mgmt",
                    bot_username="mgmt_test_bot",
                    bot_type=BotType.MANAGEMENT.value,
                    encrypted_token=cipher.encrypt(t_mgmt),
                    webhook_secret="sec_mgmt",
                )
                user_bot = TelegramBot(
                    telegram_bot_id=100002,
                    bot_name="UserSvc",
                    bot_username="user_test_bot",
                    bot_type=BotType.USER_SERVICE.value,
                    encrypted_token=cipher.encrypt(t_user),
                    webhook_secret="sec_user",
                )
                grp_bot_a = TelegramBot(
                    telegram_bot_id=100003,
                    bot_name="GrpA",
                    bot_username="grpa_test_bot",
                    bot_type=BotType.GROUP_INTERACTION.value,
                    encrypted_token=cipher.encrypt(t_grp_a),
                    webhook_secret="sec_grpa",
                )
                grp_bot_b = TelegramBot(
                    telegram_bot_id=100004,
                    bot_name="GrpB",
                    bot_username="grpb_test_bot",
                    bot_type=BotType.GROUP_INTERACTION.value,
                    encrypted_token=cipher.encrypt(t_grp_b),
                    webhook_secret="sec_grpb",
                )
                s.add_all([mgmt_bot, user_bot, grp_bot_a, grp_bot_b])
                await s.flush()

                group_a = TelegramGroup(
                    telegram_chat_id=-1009001,
                    group_name="Alpha Group",
                    interaction_bot_id=grp_bot_a.id,
                )
                group_b = TelegramGroup(
                    telegram_chat_id=-1009002,
                    group_name="Beta Group",
                    interaction_bot_id=grp_bot_b.id,
                )
                s.add_all([group_a, group_b])
                await s.commit()

            manager = BotManager(
                session_factory=session_factory,
                token_cipher=cipher,
                redis_client=redis_client,
                run_mode="webhook",
                webhook_base_url="https://example.test",
                bot_factory=bot_factory,
            )
            await manager.startup_from_database()
            assert len(manager.list_runtime_snapshots()) == 4
            assert all(
                snap.runtime_status == BotRuntimeStatus.RUNNING
                for snap in manager.list_runtime_snapshots()
            )

            # Webhook rejects missing/wrong secret
            with pytest.raises(PermissionDeniedError):
                await manager.process_webhook_update(
                    bot_id=mgmt_bot.id,
                    secret_token="wrong",
                    update_payload=_make_message_update(
                        update_id=1, chat_id=700001, chat_type="private", user_id=700001, text="/start"
                    ),
                )

            # Management Bot denies regular user, allows admin
            await manager.process_webhook_update(
                bot_id=mgmt_bot.id,
                secret_token="sec_mgmt",
                update_payload=_make_message_update(
                    update_id=2, chat_id=700002, chat_type="private", user_id=700002, text="/start"
                ),
            )
            mgmt_calls = [c for c in sessions_by_token[t_mgmt].calls if isinstance(c, SendMessage)]
            assert "无权限" in mgmt_calls[-1].text

            await manager.process_webhook_update(
                bot_id=mgmt_bot.id,
                secret_token="sec_mgmt",
                update_payload=_make_message_update(
                    update_id=3, chat_id=700001, chat_type="private", user_id=700001, text="/start"
                ),
            )
            mgmt_calls = [c for c in sessions_by_token[t_mgmt].calls if isinstance(c, SendMessage)]
            assert "管理后台" in mgmt_calls[-1].text
            assert mgmt_calls[-1].reply_markup is not None

            # User Service Bot returns read-only menu with 5 buttons
            await manager.process_webhook_update(
                bot_id=user_bot.id,
                secret_token="sec_user",
                update_payload=_make_message_update(
                    update_id=4, chat_id=700002, chat_type="private", user_id=700002, text="/start"
                ),
            )
            user_calls = [c for c in sessions_by_token[t_user].calls if isinstance(c, SendMessage)]
            assert "个人中心" in user_calls[-1].text
            flat_buttons = [
                btn.text for row in user_calls[-1].reply_markup.inline_keyboard for btn in row
            ]
            assert len(flat_buttons) == 5

            # Group Bot A serves Alpha Group and rejects Beta Group
            await manager.process_webhook_update(
                bot_id=grp_bot_a.id,
                secret_token="sec_grpa",
                update_payload=_make_message_update(
                    update_id=5, chat_id=-1009001, chat_type="supergroup", user_id=700002, text="/start"
                ),
            )
            grpa_calls = [c for c in sessions_by_token[t_grp_a].calls if isinstance(c, SendMessage)]
            assert "Alpha Group" in grpa_calls[-1].text

            await manager.process_webhook_update(
                bot_id=grp_bot_a.id,
                secret_token="sec_grpa",
                update_payload=_make_message_update(
                    update_id=6, chat_id=-1009002, chat_type="supergroup", user_id=700002, text="/start"
                ),
            )
            grpa_calls = [c for c in sessions_by_token[t_grp_a].calls if isinstance(c, SendMessage)]
            assert "未授权绑定" in grpa_calls[-1].text

            # Group Bot B serves Beta Group and rejects Alpha Group
            await manager.process_webhook_update(
                bot_id=grp_bot_b.id,
                secret_token="sec_grpb",
                update_payload=_make_message_update(
                    update_id=7, chat_id=-1009002, chat_type="supergroup", user_id=700002, text="/start"
                ),
            )
            grpb_calls = [c for c in sessions_by_token[t_grp_b].calls if isinstance(c, SendMessage)]
            assert "Beta Group" in grpb_calls[-1].text

            await manager.process_webhook_update(
                bot_id=grp_bot_b.id,
                secret_token="sec_grpb",
                update_payload=_make_message_update(
                    update_id=8, chat_id=-1009001, chat_type="supergroup", user_id=700002, text="/start"
                ),
            )
            grpb_calls = [c for c in sessions_by_token[t_grp_b].calls if isinstance(c, SendMessage)]
            assert "未授权绑定" in grpb_calls[-1].text

            # Callback anti-replay blocks duplicate callback_query id using real Redis
            dup_cb_id = "cb-phase2-dedup-test"
            await redis_client.delete(f"hhbao:cb_dedup:{user_bot.id}:{dup_cb_id}")
            cb_update = _make_callback_update(
                update_id=9,
                callback_id=dup_cb_id,
                chat_id=700002,
                chat_type="private",
                user_id=700002,
                data="user:points",
            )
            await manager.process_webhook_update(
                bot_id=user_bot.id, secret_token="sec_user", update_payload=cb_update
            )
            await manager.process_webhook_update(
                bot_id=user_bot.id, secret_token="sec_user", update_payload=cb_update
            )
            user_answers = [
                c for c in sessions_by_token[t_user].calls if isinstance(c, AnswerCallbackQuery)
            ]
            user_messages = [
                c for c in sessions_by_token[t_user].calls if isinstance(c, SendMessage)
            ]
            assert len(user_answers) == 2
            assert any("我的积分" in m.text and "可用积分：0.00" in m.text for m in user_messages)
            assert "重复提交" in (user_answers[1].text or "")
            await redis_client.delete(f"hhbao:cb_dedup:{user_bot.id}:{dup_cb_id}")

            # Stopping Group Bot A leaves remaining 3 Bots running
            await manager.stop_bot(grp_bot_a.id, update_db=True)
            assert not manager.is_running(grp_bot_a.id)
            assert sessions_by_token[t_grp_a].closed is True
            assert manager.is_running(mgmt_bot.id)
            assert manager.is_running(user_bot.id)
            assert manager.is_running(grp_bot_b.id)

            await manager.shutdown_all()
            assert len(manager.list_runtime_snapshots()) == 0
        finally:
            await outer_tx.rollback()
