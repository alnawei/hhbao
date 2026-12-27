"""Shared async pytest fixtures backed by real PostgreSQL 16 and Redis 7."""

from collections.abc import AsyncIterator

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.config import Settings, get_settings
from app.core.database import create_engine_from_settings
from app.core.redis import create_redis_client
from app.main import create_app


@pytest_asyncio.fixture
async def settings() -> Settings:
    return get_settings()


@pytest_asyncio.fixture
async def db_engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = create_engine_from_settings(settings)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Yield an AsyncSession bound to an outer transaction rolled back after each test."""
    async with db_engine.connect() as conn:
        transaction = await conn.begin()
        session = AsyncSession(
            bind=conn,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()


@pytest_asyncio.fixture
async def redis_client(settings: Settings) -> AsyncIterator[Redis]:
    client = create_redis_client(settings)
    try:
        yield client
    finally:
        await client.aclose()


@pytest_asyncio.fixture
async def api_client(
    settings: Settings,
    db_engine: AsyncEngine,
    redis_client: Redis,
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings)
    app.state.settings = settings
    app.state.db_engine = db_engine
    app.state.redis_client = redis_client
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
