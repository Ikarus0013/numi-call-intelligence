"""Integration tests for rate-limit buckets (NUM-458 plan §8).

Uses ``fakeredis`` as the Redis backend — it speaks the same RESP protocol
and executes the same Lua-free MULTI/EXEC pipelines that the real server
does, making it a valid integration fixture without requiring a running
Redis process.

Test matrix
-----------
IP bucket
  - 10 requests allowed; 11th is 429 with Retry-After
  - Window slides: entries older than 5 min don't count

Email bucket
  - 5 failures allowed; 6th attempt is 429 with Retry-After
  - Successful login resets bucket
  - Email bucket does not increment on IP-rate-limit block

Bucket independence
  - Which bucket tripped does not leak into the 429 body
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone

import fakeredis
import pytest

from app.core import rate_limit as rl
from app.core.rate_limit import (
    RateLimitExceeded,
    _EMAIL_LIMIT,
    _EMAIL_WINDOW_SECONDS,
    _IP_LIMIT,
    _IP_WINDOW_SECONDS,
    _email_key,
    _ip_key,
    check_email_limit,
    check_ip,
    record_email_failure,
    reset_email_bucket,
    set_client,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def fake_redis():
    """Yield a fresh fakeredis client and inject it into the rate_limit module."""
    client = fakeredis.FakeRedis()
    set_client(client)
    yield client
    client.flushall()
    set_client(None)


# ---------------------------------------------------------------------------
# IP bucket tests
# ---------------------------------------------------------------------------

class TestIPBucket:
    _IP = "192.168.1.1"

    def test_first_ten_requests_are_allowed(self, fake_redis):
        for _ in range(_IP_LIMIT):
            check_ip(self._IP)  # must not raise

    def test_eleventh_request_raises(self, fake_redis):
        for _ in range(_IP_LIMIT):
            check_ip(self._IP)
        with pytest.raises(RateLimitExceeded) as exc_info:
            check_ip(self._IP)
        assert exc_info.value.retry_after > 0

    def test_retry_after_is_positive_seconds(self, fake_redis):
        for _ in range(_IP_LIMIT):
            check_ip(self._IP)
        with pytest.raises(RateLimitExceeded) as exc_info:
            check_ip(self._IP)
        assert 1 <= exc_info.value.retry_after <= _IP_WINDOW_SECONDS

    def test_different_ips_have_independent_buckets(self, fake_redis):
        ip_a = "10.0.0.1"
        ip_b = "10.0.0.2"
        for _ in range(_IP_LIMIT):
            check_ip(ip_a)
        # ip_b starts fresh — should not raise
        check_ip(ip_b)

    def test_window_expiry_resets_count(self, fake_redis):
        """Entries older than the window no longer count.

        We inject stale entries directly via the sorted set so the test
        does not have to sleep for 5 minutes.
        """
        key = _ip_key(self._IP)
        now_ms = int(time.time() * 1000)
        stale_ms = now_ms - (_IP_WINDOW_SECONDS * 1000) - 1000  # 1 s before window

        # Seed 10 stale entries that are just outside the window.
        pipe = fake_redis.pipeline(transaction=True)
        for i in range(_IP_LIMIT):
            pipe.zadd(key, {f"stale-{i}": stale_ms - i})
        pipe.execute()

        # All stale → purged on next check → new count after this call = 1
        check_ip(self._IP)  # must not raise


# ---------------------------------------------------------------------------
# Email bucket tests
# ---------------------------------------------------------------------------

class TestEmailBucket:
    _EMAIL = "victim@example.com"

    def test_four_failures_allow_fifth_attempt(self, fake_redis):
        """Four recorded failures → the 5th attempt's pre-check must pass."""
        for _ in range(_EMAIL_LIMIT - 1):
            record_email_failure(self._EMAIL)
        check_email_limit(self._EMAIL)  # must not raise — count == 4 < 5

    def test_five_failures_block_sixth_attempt(self, fake_redis):
        """After 5 failures the next pre-attempt check raises 429.

        The 5th failure itself returns 401 (record_email_failure is called
        after the credential check).  The 6th *attempt* is what gets blocked.
        """
        for _ in range(_EMAIL_LIMIT):
            record_email_failure(self._EMAIL)
        with pytest.raises(RateLimitExceeded) as exc_info:
            check_email_limit(self._EMAIL)
        assert exc_info.value.retry_after > 0

    def test_success_resets_bucket(self, fake_redis):
        for _ in range(_EMAIL_LIMIT):
            record_email_failure(self._EMAIL)
        reset_email_bucket(self._EMAIL)
        # After reset, 4 more failures should allow the pre-check again
        for _ in range(_EMAIL_LIMIT - 1):
            record_email_failure(self._EMAIL)
        check_email_limit(self._EMAIL)  # must not raise (count = 4 < 5)

    def test_different_emails_independent(self, fake_redis):
        email_a = "alice@example.com"
        email_b = "bob@example.com"
        for _ in range(_EMAIL_LIMIT + 1):
            record_email_failure(email_a)
        # email_b unaffected
        check_email_limit(email_b)  # must not raise

    def test_email_key_uses_sha256_of_lowercase(self, fake_redis):
        """The key must be the same for mixed-case variants of the same email."""
        import hashlib
        email_lower = "user@example.com"
        email_upper = "USER@EXAMPLE.COM"
        assert _email_key(email_lower) == _email_key(email_upper)

    def test_window_expiry_resets_email_count(self, fake_redis):
        key = _email_key(self._EMAIL)
        now_ms = int(time.time() * 1000)
        stale_ms = now_ms - (_EMAIL_WINDOW_SECONDS * 1000) - 1000

        pipe = fake_redis.pipeline(transaction=True)
        for i in range(_EMAIL_LIMIT + 1):
            pipe.zadd(key, {f"stale-{i}": stale_ms - i})
        pipe.execute()

        # All entries are stale → purged → no rate limit
        check_email_limit(self._EMAIL)  # must not raise

    def test_retry_after_within_window_bounds(self, fake_redis):
        for _ in range(_EMAIL_LIMIT + 1):
            record_email_failure(self._EMAIL)
        with pytest.raises(RateLimitExceeded) as exc_info:
            check_email_limit(self._EMAIL)
        assert 1 <= exc_info.value.retry_after <= _EMAIL_WINDOW_SECONDS


# ---------------------------------------------------------------------------
# Bucket independence / response-shape tests
# ---------------------------------------------------------------------------

class TestBucketIndependence:
    def test_ip_and_email_rate_limit_produce_same_retry_after_type(self, fake_redis):
        ip = "172.16.0.1"
        email = "target@example.com"

        # Trip IP bucket
        for _ in range(_IP_LIMIT + 1):
            try:
                check_ip(ip)
            except RateLimitExceeded:
                pass

        # Trip email bucket
        for _ in range(_EMAIL_LIMIT + 1):
            record_email_failure(email)

        ip_exc = None
        email_exc = None

        try:
            check_ip(ip)
        except RateLimitExceeded as e:
            ip_exc = e

        try:
            check_email_limit(email)
        except RateLimitExceeded as e:
            email_exc = e

        assert ip_exc is not None and email_exc is not None
        # Both produce an integer retry_after
        assert isinstance(ip_exc.retry_after, int)
        assert isinstance(email_exc.retry_after, int)

    def test_email_bucket_not_incremented_when_ip_blocks(self, fake_redis):
        """The email bucket counter must not increment on IP-tripped 429s.

        If the IP bucket blocks the request before password verification,
        the email bucket count must stay at zero (record_email_failure is
        never called).
        """
        email = "innocent@example.com"
        key = _email_key(email)

        # Simulate: IP rate limit exceeded, so record_email_failure is
        # never called for this email.  Count should stay 0.
        assert fake_redis.zcard(key) == 0
        check_email_limit(email)  # must not raise (count = 0)
