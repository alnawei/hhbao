"""Live anomaly alert detection and Redis-deduplicated administrator notification service."""

from datetime import UTC, datetime
from typing import Protocol

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import PermissionDeniedError
from app.core.logging import get_logger
from app.repositories.bot_repository import BotRepository
from app.repositories.packet_repository import PacketRepository
from app.repositories.round_repository import RoundRepository
from app.repositories.statistics_repository import StatisticsRepository
from app.repositories.task_repository import TaskRepository
from app.schemas.admin import AlertDispatchResponse, AlertItem, AlertSummaryResponse

logger = get_logger(__name__)


class AlertNotifier(Protocol):
    """Best-effort Telegram alert notifier (implemented by BotManager)."""

    async def notify_user(self, telegram_user_id: int, text: str) -> bool: ...


def _normalize_utc(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


class AlertService:
    """Detect runtime, task, round, and ledger consistency anomalies across the platform."""

    async def list_alerts(
        self,
        session: AsyncSession,
        *,
        operator_id: int | None = None,
        now: datetime | None = None,
        lease_timeout_seconds: int = 120,
    ) -> AlertSummaryResponse:
        if operator_id is not None and not await BotRepository(session).is_active_admin_user_id(
            operator_id
        ):
            raise PermissionDeniedError("Operator user is not an active platform administrator")
        current_now = _normalize_utc(now)
        items: list[AlertItem] = []

        # 1. BOT_RUNTIME_ERROR (CRITICAL)
        for bot in await BotRepository(session).list_error_bots():
            items.append(
                AlertItem(
                    alert_code="BOT_RUNTIME_ERROR",
                    severity="CRITICAL",
                    target_type="telegram_bot",
                    target_id=str(bot.id),
                    message=f"Bot @{bot.bot_username} (#{bot.id}) 运行状态异常：{bot.last_error or 'ERROR'}",
                    occurred_at=bot.updated_at,
                    details={"bot_type": bot.bot_type, "last_error": bot.last_error},
                )
            )

        # 2. LEDGER_MISMATCH (CRITICAL)
        reconciliation = await StatisticsRepository(session).run_ledger_reconciliation(
            now=current_now
        )
        for issue in reconciliation.issues:
            items.append(
                AlertItem(
                    alert_code="LEDGER_MISMATCH",
                    severity="CRITICAL",
                    target_type=issue.target_type,
                    target_id=str(issue.target_id),
                    message=issue.message,
                    occurred_at=current_now,
                    details={
                        "category": issue.category,
                        "expected": issue.expected,
                        "actual": issue.actual,
                    },
                )
            )

        # 3. PACKET_PUBLISH_FAILED (WARNING)
        for pkt in await PacketRepository(session).list_failed_packets(limit=50):
            items.append(
                AlertItem(
                    alert_code="PACKET_PUBLISH_FAILED",
                    severity="WARNING",
                    target_type="red_packet",
                    target_id=str(pkt.id),
                    message=f"红包 {pkt.packet_no} 发布失败（重试耗尽）",
                    occurred_at=pkt.updated_at,
                    details={"packet_no": pkt.packet_no, "failure_reason": pkt.failure_reason},
                )
            )

        # 4. TASK_FAILED (WARNING)
        task_repo = TaskRepository(session)
        for task in await task_repo.list_failed_tasks(limit=50):
            items.append(
                AlertItem(
                    alert_code="TASK_FAILED",
                    severity="WARNING",
                    target_type="scheduled_task",
                    target_id=str(task.id),
                    message=f"定时任务 #{task.id} ({task.task_type}) 执行失败",
                    occurred_at=task.updated_at,
                    details={"task_type": task.task_type, "last_error": task.last_error},
                )
            )

        # 5. TASK_STALE_LEASE (WARNING)
        for task in await task_repo.list_stale_running_tasks(
            now=current_now, lease_timeout_seconds=lease_timeout_seconds, limit=50
        ):
            items.append(
                AlertItem(
                    alert_code="TASK_STALE_LEASE",
                    severity="WARNING",
                    target_type="scheduled_task",
                    target_id=str(task.id),
                    message=f"定时任务 #{task.id} ({task.task_type}) 租约超时（锁定者：{task.locked_by or '-'}）",
                    occurred_at=task.locked_at,
                    details={"task_type": task.task_type, "locked_by": task.locked_by},
                )
            )

        # 6. ROUND_STRANDED (WARNING): intermediate states + overdue ACTIVE / OFFERED
        rnd_repo = RoundRepository(session)
        stranded_ids = await rnd_repo.list_stranded_round_ids(limit=50)
        overdue_active_ids = await rnd_repo.list_overdue_active_round_ids(
            now=current_now, limit=50
        )
        overdue_offered_ids = await rnd_repo.list_overdue_offered_round_ids(
            now=current_now, limit=50
        )
        seen_rids: set[int] = set()
        for rid, reason in (
            [(r, "中间态滞留") for r in stranded_ids]
            + [(r, "已到期未结算") for r in overdue_active_ids]
            + [(r, "下一轮确认已超时") for r in overdue_offered_ids]
        ):
            if rid in seen_rids:
                continue
            seen_rids.add(rid)
            items.append(
                AlertItem(
                    alert_code="ROUND_STRANDED",
                    severity="WARNING",
                    target_type="gift_round",
                    target_id=str(rid),
                    message=f"礼包轮次 #{rid} 异常滞留：{reason}",
                    occurred_at=current_now,
                    details={"reason": reason},
                )
            )

        # 7. NEXT_ROUND_FAILED (WARNING)
        for rnd in await rnd_repo.list_failed_next_rounds(limit=50):
            items.append(
                AlertItem(
                    alert_code="NEXT_ROUND_FAILED",
                    severity="WARNING",
                    target_type="gift_round",
                    target_id=str(rnd.id),
                    message=f"礼包轮次 {rnd.round_no} 下一轮创建或发布失败",
                    occurred_at=rnd.ended_at or rnd.created_at,
                    details={"round_no": rnd.round_no},
                )
            )

        counts_by_code: dict[str, int] = {}
        critical_count = 0
        warning_count = 0
        for item in items:
            counts_by_code[item.alert_code] = counts_by_code.get(item.alert_code, 0) + 1
            if item.severity == "CRITICAL":
                critical_count += 1
            else:
                warning_count += 1

        return AlertSummaryResponse(
            checked_at=current_now,
            total_alerts=len(items),
            critical_count=critical_count,
            warning_count=warning_count,
            counts_by_code=counts_by_code,
            items=items,
        )

    async def dispatch_admin_alerts(
        self,
        session: AsyncSession,
        *,
        operator_id: int,
        notifier: AlertNotifier | None = None,
        redis_client: Redis | None = None,
        dedup_ttl_seconds: int = 300,
        now: datetime | None = None,
        lease_timeout_seconds: int = 120,
    ) -> AlertDispatchResponse:
        summary = await self.list_alerts(
            session,
            operator_id=operator_id,
            now=now,
            lease_timeout_seconds=lease_timeout_seconds,
        )
        new_alerts: list[AlertItem] = []
        skipped = 0
        for alert in summary.items:
            if redis_client is not None:
                dedup_key = (
                    f"hhbao:alert_sent:{alert.alert_code}:{alert.target_type}:{alert.target_id}"
                )
                acquired = await redis_client.set(
                    dedup_key, "1", nx=True, ex=dedup_ttl_seconds
                )
                if not acquired:
                    skipped += 1
                    continue
            new_alerts.append(alert)

        admins_notified = 0
        if new_alerts and notifier is not None:
            admin_tg_ids = await BotRepository(session).list_active_admin_telegram_ids()
            lines = [f"⚠️ 平台异常告警（新增 {len(new_alerts)} 条）"]
            for alert in new_alerts[:15]:
                lines.append(f"• [{alert.severity}] {alert.alert_code}: {alert.message}")
            if len(new_alerts) > 15:
                lines.append(f"...其余 {len(new_alerts) - 15} 条请在后台查看")
            text = "\n".join(lines)
            for tg_id in admin_tg_ids:
                try:
                    if await notifier.notify_user(tg_id, text):
                        admins_notified += 1
                except Exception as exc:
                    logger.warning(
                        "admin_alert_notify_failed",
                        telegram_user_id=tg_id,
                        error_type=type(exc).__name__,
                    )
            logger.info(
                "alert_dispatched",
                new_alerts=len(new_alerts),
                skipped_dedup=skipped,
                admins_notified=admins_notified,
            )

        return AlertDispatchResponse(
            total_alerts=summary.total_alerts,
            new_alerts_dispatched=len(new_alerts),
            admins_notified=admins_notified,
            skipped_dedup=skipped,
            alerts=new_alerts,
        )
