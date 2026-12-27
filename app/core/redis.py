"""Async Redis client helper and connectivity check."""

from typing import Any

from redis.asyncio import Redis

from app.config import Settings


def create_redis_client(settings: Settings) -> Redis:
    """Create an async Redis client using UTF-8 decoded responses."""
    return Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )


async def check_redis_health(client: Redis) -> dict[str, Any]:
    """Verify Redis availability via PING."""
    pong = await client.ping()
    return {"status": "ok" if pong else "error"}
