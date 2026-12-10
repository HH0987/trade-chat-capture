"""Redis coordination: one rate limit shared by every process, one runner per job.

Runs against a real Redis when TRADECHAT_TEST_REDIS is set (CI starts one); skipped otherwise.
"""

import asyncio
import os
import threading
import time

import pytest

from tradechat import coordination
from tradechat.coordination import RedisRateLimiter, job_lock

REDIS_URL = os.environ.get("TRADECHAT_TEST_REDIS")
pytestmark = pytest.mark.skipif(not REDIS_URL, reason="set TRADECHAT_TEST_REDIS to run against Redis")


@pytest.fixture
def client(monkeypatch):
    import redis

    c = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    c.flushdb()
    monkeypatch.setattr(coordination, "get_redis", lambda: c)
    coordination._limiters.clear()
    yield c
    coordination._limiters.clear()


def test_workers_share_one_budget(client):
    # Two limiter objects, as two separate workers would have, at 600 calls a minute (10 a second).
    a = RedisRateLimiter(client, "m", 600)
    b = RedisRateLimiter(client, "m", 600)
    assert a.acquire(blocking=False)  # the bucket starts with one token
    assert not b.acquire(blocking=False)  # b sees that a just took it
    taken = 0
    start = time.monotonic()

    def worker(lim):
        nonlocal taken
        for _ in range(5):
            lim.acquire()
            taken += 1

    threads = [threading.Thread(target=worker, args=(lim,)) for lim in (a, b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.monotonic() - start
    assert taken == 10
    assert elapsed >= 0.85  # 10 calls at 10 a second, shared, not 10 a second each


def test_async_acquire_waits_for_a_token(client):
    lim = RedisRateLimiter(client, "async", 1200)  # one token every 50 ms
    lim.acquire()
    start = time.monotonic()
    assert asyncio.run(lim.aacquire())
    assert time.monotonic() - start >= 0.03


def test_make_llm_uses_the_shared_limiter(client):
    assert isinstance(coordination.rate_limiter("google_genai:x", 12), RedisRateLimiter)
    assert coordination.rate_limiter("google_genai:x", 12) is coordination.rate_limiter("google_genai:x", 12)


def test_job_lock_is_exclusive_and_expires(client):
    with job_lock("J1") as first:
        assert first
        with job_lock("J1") as second:
            assert not second  # a duplicate delivery while the first runs
    with job_lock("J1") as again:
        assert again  # released after the first finished

    with job_lock("J2", ttl_s=1) as held:
        assert held
        time.sleep(1.1)  # the holder stalls past its expiry...
        with job_lock("J2") as taken_over:
            assert taken_over  # ...so another worker can take over


def test_stale_owner_cannot_release_new_lock(client):
    with job_lock("J3", ttl_s=1):
        time.sleep(1.1)
        client.set("tradechat:job:J3", "someone-else", ex=60)
    assert client.get("tradechat:job:J3") == "someone-else"


def test_duplicate_delivery_is_skipped(client, tmp_path):
    from tradechat.jobs import JobStore
    from tradechat.store import TradeStore
    from tradechat.worker import process_job

    s = TradeStore(f"sqlite:///{tmp_path}/j.db")
    s.reset()
    job, _ = JobStore(s).submit("ask", {"question": "net Brent?"}, "u")
    with job_lock(job["job_id"]):  # another worker is on it
        assert asyncio.run(process_job(job["job_id"], s)) is None
    assert JobStore(s).get(job["job_id"])["attempts"] == 0
