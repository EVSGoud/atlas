"""Token-bucket rate limits per (key, bucket), kept in memory. Buckets can have their own rate (sign-in is much
stricter than chat)."""
from __future__ import annotations

import time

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

