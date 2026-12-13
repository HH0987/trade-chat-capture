"""Coordination between workers through Redis: one shared rate limit, and one runner per job.

In AWS many worker Lambdas run at once, and each used to keep its own count of model calls.
Ten workers allowed 12 calls a minute each would send 120 and hit the provider's limit
together. And SQS delivers each message at least once, so two workers can pick up the same
job at the same moment.

Redis is the shared memory that fixes both:
- ``RedisRateLimiter``: a token bucket held in Redis and updated by a Lua script, so taking a
  token is one atomic step and every worker draws from the same bucket. It uses Redis's own
  clock, so machines with drifting clocks still agree. Every model call takes a token from
  it first, so extraction, tagging and questions share one budget.
- ``job_lock``: ``SET key token NX EX ttl``. Only one worker gets it; the others skip the
  job. If the holder crashes the lock expires, and SQS redelivers the job to someone else.
  Release checks the token, so a slow worker can't delete a lock that has since passed to
  another.

Without ``TRADECHAT_REDIS_URL`` everything falls back to one process: an in-memory rate
limiter and no job lock, which is right for local use and tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
import uuid
from collections.abc import Iterator
from functools import cache
from typing import Any

from .settings import settings

log = logging.getLogger("tradechat.coordination")

KEY_PREFIX = "tradechat:"
JOB_LOCK_TTL_S = 900  # longer than a job's slowest normal run; a crashed worker's lock expires after this
POLL_FLOOR_S = 0.05  # shortest wait between attempts when the bucket is empty

# Take one token if there is one. Refill continuously at `rate` per second up to `capacity`.
# Returns 0 if a token was taken, else the milliseconds until one will be available.
TOKEN_BUCKET = """
local key, rate, capacity = KEYS[1], tonumber(ARGV[1]), tonumber(ARGV[2])
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local state = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1]) or capacity
local ts = tonumber(state[2]) or now
tokens = math.min(capacity, tokens + (now - ts) * rate / 1000)
local wait = 0
if tokens >= 1 then
  tokens = tokens - 1
else
  wait = math.ceil((1 - tokens) * 1000 / rate)
end
redis.call('HSET', key, 'tokens', tokens, 'ts', now)
redis.call('PEXPIRE', key, math.ceil(capacity * 1000 / rate) + 60000)
return wait
"""

# Delete the lock only if we still hold it.
RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""


@cache
def get_redis() -> Any:
    """Return the shared Redis client, or None when TRADECHAT_REDIS_URL isn't set."""
    url = settings().redis_url
    if not url:
        return None
    import redis

    return redis.Redis.from_url(url, decode_responses=True, socket_timeout=5, health_check_interval=30)


class RateLimiter:
    """A token bucket: one token per model call, refilled at a steady rate, holding at most `burst`."""

    def try_acquire(self) -> float:
        """Take a token if one is free. Returns 0, or the seconds to wait for the next one."""
        raise NotImplementedError

    def acquire(self, *, blocking: bool = True) -> bool:
        """Take a token, waiting for one unless blocking is False."""
        while (wait := self.try_acquire()) > 0:
            if not blocking:
                return False
            time.sleep(max(wait, POLL_FLOOR_S))
        return True

    async def aacquire(self, *, blocking: bool = True) -> bool:
        """Async version of acquire: only the wait is async."""
        while (wait := await asyncio.to_thread(self.try_acquire)) > 0:
            if not blocking:
                return False
            await asyncio.sleep(max(wait, POLL_FLOOR_S))
        return True


class InMemoryRateLimiter(RateLimiter):
    """The bucket held in this process: right for one worker, local runs and tests."""

    def __init__(self, requests_per_minute: float, burst: int = 1):
        self.rate = requests_per_minute / 60
        self.capacity = float(burst)
        self._tokens = float(burst)
        self._ts = time.monotonic()
        self._lock = threading.Lock()

    def try_acquire(self) -> float:
        """Take a token if one is free. Returns 0, or the seconds to wait for the next one."""
        with self._lock:
            now = time.monotonic()
            self._tokens = min(self.capacity, self._tokens + (now - self._ts) * self.rate)
            self._ts = now
            if self._tokens >= 1:
                self._tokens -= 1
                return 0.0
            return (1 - self._tokens) / self.rate


class RedisRateLimiter(RateLimiter):
    """The same bucket in Redis, shared by every process that uses the same key."""

    def __init__(self, client: Any, key: str, requests_per_minute: float, burst: int = 1):
        self.client = client
        self.key = KEY_PREFIX + "ratelimit:" + key
        self.rate = requests_per_minute / 60
        self.capacity = burst
        self._take = client.register_script(TOKEN_BUCKET)

    def try_acquire(self) -> float:
        """Take a token if one is free. Returns 0, or the seconds to wait for the next one."""
        return float(self._take(keys=[self.key], args=[self.rate, self.capacity])) / 1000


_limiters: dict[tuple[str, float], RateLimiter] = {}


def rate_limiter(model: str, requests_per_minute: float) -> RateLimiter:
    """One limiter per model and rate: shared through Redis when configured, else in this process."""
    key = (model, requests_per_minute)
    if key not in _limiters:
        client = get_redis()
        if client is not None:
            _limiters[key] = RedisRateLimiter(client, model, requests_per_minute)
        else:
            _limiters[key] = InMemoryRateLimiter(requests_per_minute)
    return _limiters[key]


@contextlib.contextmanager
def job_lock(job_id: str, ttl_s: int = JOB_LOCK_TTL_S) -> Iterator[bool]:
    """Hold the job's lock while the block runs. Yields False if another worker holds it.

    Without Redis it always yields True: one process can't race itself.
    """
    client = get_redis()
    if client is None:
        yield True
        return
    key = KEY_PREFIX + "job:" + job_id
    token = uuid.uuid4().hex
    got = bool(client.set(key, token, nx=True, ex=ttl_s))
    try:
        yield got
    finally:
        if got:
            client.register_script(RELEASE)(keys=[key], args=[token])
