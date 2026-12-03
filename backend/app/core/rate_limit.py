"""app/core/rate_limit.py — Redis sliding-window rate-limiter (NUM-458 plan §8).

Two independent buckets protect the login endpoint:

* **IP bucket**   ``ratelimit:login:ip:<ip>``
  Counts **every** login request. Limit: 10 / 5 min.

* **Email bucket**  ``ratelimit:login:email:<sha256(lower(email))>``
  Counts **failure-only** events. Limit: 5 / 15 min. Reset on success.

Both buckets must pass before a login attempt is processed.
429 responses always include a ``Retry-After`` header (seconds until the
oldest window entry expires).  The response body is the same regardless of
which bucket tripped so callers cannot distinguish the two.

Usage in auth endpoints
-----------------------
Before the attempt::

    check_ip(ip)          # increments IP counter; raises on over-limit
    check_email_limit(email)  # read-only; raises if already exhausted

After a failed attempt::

    record_email_failure(email)  # increments email failure counter

After a successful attempt::

    reset_email_bucket(email)  # clears the email bucket

Swapping the Redis client in tests
-----------------------------------
Inject a fake client via :func:`set_client`.  The module-level ``_client``
is replaced and restored by the test fixture so unit tests never need a real
Redis server.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from typing import Protocol

# ---------------------------------------------------------------------------
# Bucket configuration
# ---------------------------------------------------------------------------

_IP_WINDOW_SECONDS: int = 5 * 60    # 5 minutes
_IP_LIMIT: int = 10                  # max requests per window

_EMAIL_WINDOW_SECONDS: int = 15 * 60  # 15 minutes
_EMAIL_LIMIT: int = 5                   # max failures per window


# ---------------------------------------------------------------------------
# Redis client — lazy-loaded from settings
# ---------------------------------------------------------------------------

class _RedisProto(Protocol):  # pragma: no cover
    """Minimal interface we use from the Redis client."""

    def pipeline(self, transaction: bool = True): ...
    def delete(self, *keys: str) -> int: ...


_client: _RedisProto | None = None


def get_client() -> _RedisProto:
    """Return the global Redis client, initialising it on first call."""
    global _client
    if _client is None:
        import redis as _redis

        from app.core.config import settings

        _client = _redis.from_url(settings.redis_url, decode_responses=False)
    return _client


def set_client(client: _RedisProto | None) -> None:
    """Replace the module-level Redis client (used by tests)."""
    global _client
    _client = client


# ---------------------------------------------------------------------------
# Key helpers
# ---------------------------------------------------------------------------


def _ip_key(ip: str) -> str:
    return f"ratelimit:login:ip:{ip}"


def _email_key(email: str) -> str:
    digest = hashlib.sha256(email.lower().encode("utf-8")).hexdigest()
    return f"ratelimit:login:email:{digest}"


# ---------------------------------------------------------------------------
# Sliding-window primitives
# ---------------------------------------------------------------------------


def _add_to_window(client: _RedisProto, key: str, window_seconds: int) -> tuple[int, list]:
    """Add one entry to the sorted-set window; return (new_count, oldest_entries).

    Uses a pipeline so the remove-old + add + count is atomic.
    """
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - window_seconds * 1000
    member = uuid.uuid4().hex  # unique member → no ZADD NX collision

    pipe = client.pipeline(transaction=True)
    pipe.zremrangebyscore(key, 0, cutoff_ms)           # purge expired
    pipe.zadd(key, {member: now_ms})                    # record attempt
    pipe.zcard(key)                                     # new count
    pipe.expire(key, window_seconds)                    # safety TTL
    pipe.zrange(key, 0, 0, withscores=True)            # oldest entry for Retry-After
    results = pipe.execute()

    count: int = results[2]
    oldest: list = results[4]
    return count, oldest


def _read_window(client: _RedisProto, key: str, window_seconds: int) -> tuple[int, list]:
    """Purge expired entries and return (count, oldest_entries) without adding."""
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - window_seconds * 1000

    pipe = client.pipeline(transaction=True)
    pipe.zremrangebyscore(key, 0, cutoff_ms)
    pipe.zcard(key)
    pipe.zrange(key, 0, 0, withscores=True)
    results = pipe.execute()

    count: int = results[1]
    oldest: list = results[2]
    return count, oldest


def _compute_retry_after(oldest: list, window_ms: int) -> int:
    """Seconds until the oldest window entry expires."""
    if not oldest:
        return window_ms // 1000
    oldest_ms = int(oldest[0][1])
    now_ms = int(time.time() * 1000)
    return max(1, ((oldest_ms + window_ms) - now_ms) // 1000)


# ---------------------------------------------------------------------------
# Public exception
# ---------------------------------------------------------------------------


class RateLimitExceeded(Exception):
    """Raised when a rate-limit bucket is exhausted.

    Attributes
    ----------
    retry_after : int
        Seconds until the caller may retry (for ``Retry-After`` header).
    """

    def __init__(self, retry_after: int) -> None:
        super().__init__(f"rate limit exceeded, retry after {retry_after}s")
        self.retry_after = retry_after


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def check_ip(ip: str) -> None:
    """Increment IP bucket and raise :exc:`RateLimitExceeded` if over limit.

    Called on **every** login attempt before password verification begins.
    """
    client = get_client()
    count, oldest = _add_to_window(client, _ip_key(ip), _IP_WINDOW_SECONDS)
    if count > _IP_LIMIT:
        retry = _compute_retry_after(oldest, _IP_WINDOW_SECONDS * 1000)
        raise RateLimitExceeded(retry)


def check_email_limit(email: str) -> None:
    """Check the email failure bucket **without** incrementing.

    Raises :exc:`RateLimitExceeded` if the bucket is already at or over
    its limit.  Callers call this *before* the password attempt; they call
    :func:`record_email_failure` *after* a failed attempt.
    """
    client = get_client()
    count, oldest = _read_window(client, _email_key(email), _EMAIL_WINDOW_SECONDS)
    if count >= _EMAIL_LIMIT:
        retry = _compute_retry_after(oldest, _EMAIL_WINDOW_SECONDS * 1000)
        raise RateLimitExceeded(retry)


def record_email_failure(email: str) -> None:
    """Record one login failure in the email bucket.

    Does **not** raise — the caller still returns 401 so the response body
    cannot distinguish "rate limit hit on this request" from "account
    locked from prior requests".  The *next* pre-attempt
    :func:`check_email_limit` call will raise 429 if the limit is reached.
    """
    client = get_client()
    _add_to_window(client, _email_key(email), _EMAIL_WINDOW_SECONDS)


def reset_email_bucket(email: str) -> None:
    """Delete the email failure bucket after a successful login."""
    get_client().delete(_email_key(email))


# ---------------------------------------------------------------------------
# Verify-email resend rate-limit (NUM-459)
# Two independent windows: 1/min and 5/24h per email address.
# Both check-and-record in one call. Returns True when allowed, False when
# rate-limited. The caller silently discards the send instead of raising 429
# (anti-enumeration: the endpoint always returns 204).
# ---------------------------------------------------------------------------

_VERIFY_EMAIL_MIN_WINDOW: int = 60              # 1 minute
_VERIFY_EMAIL_MIN_LIMIT: int = 1                # max resends per minute

_VERIFY_EMAIL_DAY_WINDOW: int = 24 * 60 * 60   # 24 hours
_VERIFY_EMAIL_DAY_LIMIT: int = 5               # max resends per 24 h


def _verify_email_min_key(email: str) -> str:
    digest = hashlib.sha256(email.lower().encode("utf-8")).hexdigest()
    return f"ratelimit:verify-email:min:{digest}"


def _verify_email_day_key(email: str) -> str:
    digest = hashlib.sha256(email.lower().encode("utf-8")).hexdigest()
    return f"ratelimit:verify-email:day:{digest}"


# ---------------------------------------------------------------------------
# Invite activate rate-limit (NUM-563)
# 10 POST /api/invites/activate per IP per 15 minutes. Check-and-record
# on every attempt; on over-limit raise RateLimitExceeded so the route
# returns 429 with a Retry-After header.
# ---------------------------------------------------------------------------

_INVITE_ACTIVATE_WINDOW_SECONDS: int = 15 * 60
_INVITE_ACTIVATE_LIMIT: int = 10


def _invite_activate_key(ip: str) -> str:
    return f"ratelimit:invite-activate:ip:{ip}"


def check_invite_activate_ip(ip: str) -> None:
    """Increment IP bucket for POST /api/invites/activate and raise on over-limit."""
    client = get_client()
    count, oldest = _add_to_window(
        client, _invite_activate_key(ip), _INVITE_ACTIVATE_WINDOW_SECONDS
    )
    if count > _INVITE_ACTIVATE_LIMIT:
        retry = _compute_retry_after(oldest, _INVITE_ACTIVATE_WINDOW_SECONDS * 1000)
        raise RateLimitExceeded(retry)


# ---------------------------------------------------------------------------
# Signup rate-limit (NUM-1400)
# 10 POST /auth/signup per IP per hour. Second line of defense behind the
# Caddy edge zone (signup_per_ip, 5/h): this bucket still holds for traffic
# that reaches the app without passing the edge (direct docker-network calls,
# a misconfigured Caddyfile). Raises so the route returns 429 + Retry-After
# via the app-level RateLimitExceeded handler.
# ---------------------------------------------------------------------------

_SIGNUP_WINDOW_SECONDS: int = 60 * 60
_SIGNUP_IP_LIMIT: int = 10


def _signup_ip_key(ip: str) -> str:
    return f"ratelimit:signup:ip:{ip}"


def check_signup_ip(ip: str) -> None:
    """Increment the signup IP bucket and raise on over-limit."""
    client = get_client()
    count, oldest = _add_to_window(client, _signup_ip_key(ip), _SIGNUP_WINDOW_SECONDS)
    if count > _SIGNUP_IP_LIMIT:
        retry = _compute_retry_after(oldest, _SIGNUP_WINDOW_SECONDS * 1000)
        raise RateLimitExceeded(retry)


# ---------------------------------------------------------------------------
# Integration-request rate-limit (NUM-1364)
# 20 POST /integrations/requests per user per hour. The endpoint is
# authenticated, so the bucket is per user id rather than per IP; without it
# the "Other" card lets any member insert unbounded 2 KB rows.
# ---------------------------------------------------------------------------

_INTEGRATION_REQUEST_WINDOW_SECONDS: int = 60 * 60
_INTEGRATION_REQUEST_LIMIT: int = 20


def _integration_request_key(user_id: str) -> str:
    return f"ratelimit:integration-request:user:{user_id}"


def check_integration_request_user(user_id: str) -> None:
    """Increment the per-user POST /integrations/requests bucket; raise on over-limit."""
    client = get_client()
    count, oldest = _add_to_window(
        client, _integration_request_key(user_id), _INTEGRATION_REQUEST_WINDOW_SECONDS
    )
    if count > _INTEGRATION_REQUEST_LIMIT:
        retry = _compute_retry_after(oldest, _INTEGRATION_REQUEST_WINDOW_SECONDS * 1000)
        raise RateLimitExceeded(retry)


# ---------------------------------------------------------------------------
# Calendar events read rate-limit (NUM-1338)
# GET /calendar/events triggers an outbound Google window read that can occupy
# an anyio threadpool slot for the full fetch. One authenticated user must not
# be able to fan out unbounded concurrent reads and starve unrelated routes, so
# every call check-and-records against a per-user bucket. 30/min is generous for
# a UI list refresh while bounding a single account's burst.
# ---------------------------------------------------------------------------

_CALENDAR_EVENTS_WINDOW_SECONDS: int = 60
_CALENDAR_EVENTS_LIMIT: int = 30


def _calendar_events_key(user_id: str) -> str:
    return f"ratelimit:calendar:events:{user_id}"


def check_calendar_events(user_id: str) -> None:
    """Increment the per-user calendar-events bucket; raise on over-limit."""
    client = get_client()
    count, oldest = _add_to_window(
        client, _calendar_events_key(user_id), _CALENDAR_EVENTS_WINDOW_SECONDS
    )
    if count > _CALENDAR_EVENTS_LIMIT:
        retry = _compute_retry_after(oldest, _CALENDAR_EVENTS_WINDOW_SECONDS * 1000)
        raise RateLimitExceeded(retry)


def check_verify_email_resend(email: str) -> bool:
    """Check and record a verify-email resend attempt.

    Returns
    -------
    True
        The request is within limits — the caller should send the email.
    False
        The request exceeds the 1/min or 5/24h limit — the caller should
        silently skip the send and still return 204.

    Both windows are read before recording so that rate-limited attempts do
    not consume quota.
    """
    client = get_client()
    # Read both windows without incrementing.
    count_min, _ = _read_window(client, _verify_email_min_key(email), _VERIFY_EMAIL_MIN_WINDOW)
    count_day, _ = _read_window(client, _verify_email_day_key(email), _VERIFY_EMAIL_DAY_WINDOW)

    if count_min >= _VERIFY_EMAIL_MIN_LIMIT or count_day >= _VERIFY_EMAIL_DAY_LIMIT:
        return False

    # Within limits — record the attempt in both windows.
    _add_to_window(client, _verify_email_min_key(email), _VERIFY_EMAIL_MIN_WINDOW)
    _add_to_window(client, _verify_email_day_key(email), _VERIFY_EMAIL_DAY_WINDOW)
    return True
