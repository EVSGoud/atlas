"""Token-bucket rate limits per (key, bucket). Local mode keeps buckets in memory; cloud mode keeps
them in Redis so every API replica shares one count. Buckets can have their own rate (sign-in is
much stricter than chat)."""
from __future__ import annotations

import math
import time
from typing import Any

from atlas.core.errors import RateLimited
from atlas.core.logging import get_logger

log = get_logger("atlas.ratelimit")
Rates = dict[str, tuple[float, int]]          # bucket -> (per minute, burst)


class RateLimiter:
    def __init__(self, rate_per_min: float = 30, burst: int = 10, rates: Rates | None = None) -> None:
        self.default = (rate_per_min, burst)
        self.rates = rates or {}
        self.state: dict[tuple[str, str], tuple[float, float]] = {}

    def _rate(self, bucket: str) -> tuple[float, int]:
        per_min, burst = self.rates.get(bucket, self.default)
        return per_min / 60.0, burst

    async def check(self, key: str, bucket: str) -> None:
        """Use one request from the key's bucket; RateLimited if it's empty."""
        rate, burst = self._rate(bucket)
        now = time.time()
        tokens, last = self.state.get((key, bucket), (float(burst), now))
        tokens = min(burst, tokens + (now - last) * rate)
        if tokens < 1:
            raise RateLimited("too many requests, try again shortly")
        self.state[(key, bucket)] = (tokens - 1, now)


# Runs atomically inside Redis and uses Redis's clock, so replicas with skewed clocks agree.
_BUCKET = """
local rate, burst = tonumber(ARGV[1]), tonumber(ARGV[2])
local t = redis.call('TIME'); local now = tonumber(t[1]) + tonumber(t[2]) / 1e6
local v = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(v[1]) or burst
local ts = tonumber(v[2]) or now
tokens = math.min(burst, tokens + (now - ts) * rate)
local ok = 0
if tokens >= 1 then tokens = tokens - 1; ok = 1 end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
return ok
"""


class RedisRateLimiter(RateLimiter):
    """If Redis is unreachable the request is let through (and logged): an outage of the limiter
    must not take sign-in down. Account lockout still applies, since it lives in the database."""

    def __init__(self, redis_url: str, rate_per_min: float = 30, burst: int = 10, rates: Rates | None = None) -> None:
        super().__init__(rate_per_min, burst, rates)
        from redis.asyncio import Redis
        self.redis: Any = Redis.from_url(redis_url)
        self._script = self.redis.register_script(_BUCKET)

    async def check(self, key: str, bucket: str) -> None:
        """Use one request from the key's bucket in Redis, shared by every API replica; RateLimited if it's empty."""
        rate, burst = self._rate(bucket)
        try:
            ok = await self._script(keys=[f"atlas:rl:{bucket}:{key}"], args=[rate, burst, math.ceil(burst / rate) + 1])
        except Exception as e:  # noqa: BLE001
            log.warning("rate limiter unavailable, allowing request: %s", e)
            return
        if not ok:
            raise RateLimited("too many requests, try again shortly")

    async def close(self) -> None:
        """Close the Redis connection."""
        await self.redis.aclose()
