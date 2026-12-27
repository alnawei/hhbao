"""FastAPI application entrypoint with lifecycle management and health probes."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.config import Settings, get_settings
from app.core.database import (
    check_database_health,
    create_engine_from_settings,
    create_session_factory,
)
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.redis import check_redis_health, create_redis_client

logger = get_logger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    active_settings = settings or get_settings()
    configure_logging(active_settings.log_level, active_settings.log_format)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine_from_settings(active_settings)
        redis_client = create_redis_client(active_settings)
        app.state.settings = active_settings
        app.state.db_engine = engine
        app.state.session_factory = create_session_factory(engine)
        app.state.redis_client = redis_client
        logger.info(
            "app_startup",
            app_name=active_settings.app_name,
            env=active_settings.app_env,
            timezone=active_settings.default_timezone,
        )
        try:
            yield
        finally:
            await redis_client.aclose()
            await engine.dispose()
            logger.info("app_shutdown", app_name=active_settings.app_name)

    app = FastAPI(
        title=active_settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )
    register_exception_handlers(app)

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

        return JSONResponse(
            status_code=200 if overall_ok else 503,
            content={"status": "ok" if overall_ok else "error", "checks": checks},
        )

    return app


app = create_app()
