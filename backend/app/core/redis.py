"""Redis connection and caching utilities."""
import json
from typing import Any, Optional
from datetime import timedelta
import redis.asyncio as redis
from app.core.config import get_settings

settings = get_settings()

# Redis connection pool
redis_pool: Optional[redis.ConnectionPool] = None
redis_client: Optional[redis.Redis] = None


async def init_redis() -> redis.Redis:
    """Initialize Redis connection."""
    global redis_pool, redis_client
    
    if redis_client is None:
        redis_pool = redis.ConnectionPool.from_url(
            settings.REDIS_URL,
            encoding="utf-8",
            decode_responses=True,
        )
        redis_client = redis.Redis(connection_pool=redis_pool)
    
    return redis_client


async def get_redis() -> redis.Redis:
    """Get Redis client instance."""
    global redis_client
    if redis_client is None:
        await init_redis()
    return redis_client


async def close_redis() -> None:
    """Close Redis connection."""
    global redis_client, redis_pool
    if redis_client:
        await redis_client.close()
        redis_client = None
    if redis_pool:
        await redis_pool.disconnect()
        redis_pool = None


class RedisCache:
    """Redis-based caching utility."""
    
    def __init__(self, client: redis.Redis, prefix: str = "fios"):
        self.client = client
        self.prefix = prefix
    
    def _key(self, key: str) -> str:
        return f"{self.prefix}:{key}"
    
    async def get(self, key: str) -> Optional[Any]:
        """Get value from cache."""
        value = await self.client.get(self._key(key))
        if value:
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return value
        return None
    
    async def set(
        self,
        key: str,
        value: Any,
        ttl: Optional[int] = None,
    ) -> None:
        """Set value in cache with optional TTL."""
        if isinstance(value, (dict, list)):
            value = json.dumps(value)
        await self.client.set(self._key(key), value, ex=ttl)
    
    async def delete(self, key: str) -> None:
        """Delete key from cache."""
        await self.client.delete(self._key(key))
    
    async def exists(self, key: str) -> bool:
        """Check if key exists in cache."""
        return await self.client.exists(self._key(key)) > 0
    
    async def expire(self, key: str, ttl: int) -> None:
        """Set expiration time for key."""
        await self.client.expire(self._key(key), ttl)
    
    async def incr(self, key: str) -> int:
        """Increment counter."""
        return await self.client.incr(self._key(key))
    
    async def get_ttl(self, key: str) -> int:
        """Get remaining TTL for key."""
        return await self.client.ttl(self._key(key))
    
    async def clear_pattern(self, pattern: str) -> int:
        """Delete all keys matching pattern."""
        keys = await self.client.keys(f"{self.prefix}:{pattern}")
        if keys:
            return await self.client.delete(*keys)
        return 0
