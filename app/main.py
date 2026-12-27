"""FastAPI application entrypoint with lifecycle management, BotManager, and health probes."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.api import admin_ops as admin_ops_api
from app.api import bots as bots_api
from app.api import groups as groups_api
from app.api import invitations as invitations_api
from app.api import packets as packets_api
from app.api import points as points_api
from app.api import rounds as rounds_api
from app.api import staff as staff_api
from app.api import users as users_api
from app.api import webhooks as webhooks_api
from app.bots.manager import BotManager
from app.bots.telegram_client import AiogramTokenVerifier
from app.config import Settings, get_settings
from app.core.database import (
    check_database_health,
    create_engine_from_settings,
    create_session_factory,
)
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.redis import check_redis_health, create_redis_client
from app.core.security import TokenCipher
from app.models.enums import BotRuntimeStatus
from app.services.task_recovery_service import TaskRecoveryService
from app.tasks.packet_tasks import PacketTaskProcessor, PacketTaskRunner
from app.tasks.round_tasks import RoundTaskProcessor

logger = get_logger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    active_settings = settings or get_settings()
    configure_logging(active_settings.log_level, active_settings.log_format)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine_from_settings(active_settings)
        session_factory = create_session_factory(engine)
        redis_client = create_redis_client(active_settings)
        token_cipher = (
            TokenCipher(active_settings.token_encryption_key)
            if active_settings.token_encryption_key.strip()
            else None
        )
        token_verifier = AiogramTokenVerifier()
        bot_manager = BotManager(
            session_factory=session_factory,
            token_cipher=token_cipher,
            redis_client=redis_client,
            run_mode=active_settings.bot_run_mode,
            webhook_base_url=active_settings.webhook_base_url,
            token_verifier=token_verifier,
        )
        task_processor = PacketTaskProcessor(
            session_factory=session_factory,
            publisher=bot_manager,
        )
        round_processor = RoundTaskProcessor(
            session_factory=session_factory,
            publisher=bot_manager,
            offer_notifier=bot_manager,
        )
        recovery_service = TaskRecoveryService(
            session_factory=session_factory,
            publisher=bot_manager,
            offer_notifier=bot_manager,
        )
        task_runner = PacketTaskRunner(
            task_processor,
            round_processor=round_processor,
            recovery_service=recovery_service,
            poll_interval_seconds=active_settings.task_poll_interval_seconds,
        )

        app.state.settings = active_settings
        app.state.db_engine = engine
        app.state.session_factory = session_factory
        app.state.redis_client = redis_client
        app.state.token_cipher = token_cipher
        app.state.token_verifier = token_verifier
        app.state.bot_manager = bot_manager
        app.state.packet_task_processor = task_processor
        app.state.round_task_processor = round_processor
        app.state.task_recovery_service = recovery_service
        app.state.packet_task_runner = task_runner

        if active_settings.bot_autostart:
            await bot_manager.startup_from_database()
        if active_settings.task_worker_enabled:
            task_runner.start()

        logger.info(
            "app_startup",
            app_name=active_settings.app_name,
            env=active_settings.app_env,
            timezone=active_settings.default_timezone,
            bot_run_mode=active_settings.bot_run_mode,
            bot_autostart=active_settings.bot_autostart,
            task_worker_enabled=active_settings.task_worker_enabled,
        )
        try:
            yield
        finally:
            await task_runner.stop()
            await bot_manager.shutdown_all()
            await redis_client.aclose()
            await engine.dispose()
            logger.info("app_shutdown", app_name=active_settings.app_name)

    app = FastAPI(
        title=active_settings.app_name,
        version="0.7.0",
        lifespan=lifespan,
    )
    register_exception_handlers(app)
    app.include_router(bots_api.router)
    app.include_router(groups_api.router)
    app.include_router(users_api.router)
    app.include_router(points_api.router)
    app.include_router(packets_api.router)
    app.include_router(rounds_api.router)
    app.include_router(staff_api.router)
    app.include_router(invitations_api.router)
    app.include_router(admin_ops_api.router)
    app.include_router(webhooks_api.router)

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "service": active_settings.app_name,
            "env": active_settings.app_env,
        }

    @app.get("/ready", tags=["system"])
    async def ready() -> JSONResponse:
        checks: dict[str, Any] = {}
        overall_ok = True

        try:
            db_check = await check_database_health(app.state.db_engine)
            checks["database"] = db_check
            if db_check.get("status") != "ok":
                overall_ok = False
        except Exception as exc:  # pragma: no cover - defensive runtime guard
            logger.warning("readiness_database_failed", error=str(exc))
            checks["database"] = {"status": "error", "error": str(exc)}
            overall_ok = False

        try:
            redis_check = await check_redis_health(app.state.redis_client)
            checks["redis"] = redis_check
            if redis_check.get("status") != "ok":
                overall_ok = False
        except Exception as exc:  # pragma: no cover - defensive runtime guard
            logger.warning("readiness_redis_failed", error=str(exc))
            checks["redis"] = {"status": "error", "error": str(exc)}
            overall_ok = False

        bot_manager: BotManager | None = getattr(app.state, "bot_manager", None)
        if bot_manager is not None:
            snapshots = bot_manager.list_runtime_snapshots()
            running_count = sum(
                1 for s in snapshots if s.runtime_status == BotRuntimeStatus.RUNNING
            )
            error_count = sum(
                1 for s in snapshots if s.runtime_status == BotRuntimeStatus.ERROR
            )
            checks["bots"] = {
                "run_mode": bot_manager.run_mode,
                "registered": len(snapshots),
                "running": running_count,
                "errors": error_count,
            }

        return JSONResponse(
            status_code=200 if overall_ok else 503,
            content={"status": "ok" if overall_ok else "error", "checks": checks},
        )

    return app


app = create_app()
