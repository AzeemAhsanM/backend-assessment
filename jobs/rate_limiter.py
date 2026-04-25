"""
Section 2: Redis Rate Limiter — Sliding Window Algorithm
=========================================================

WHY SLIDING WINDOW over Token Bucket or Fixed Window:
------------------------------------------------------
Fixed Window (INCR + EXPIRE):
  - Simple but has a "burst problem": if limit=200/min, a user can send
    200 at 00:59 and 200 more at 01:01 — 400 in 2 seconds.
  - The window resets hard at boundaries, allowing boundary bursts.

Token Bucket (DECR + TTL):
  - Allows smooth bursts up to bucket size.
  - Good for API throttling where you want to allow short bursts.
  - More complex to implement correctly with TTL logic.

Sliding Window (Sorted Set + ZREMRANGEBYSCORE):
  - Each request is stored as a timestamped member in a Redis sorted set.
  - To check the limit: count members within (now - window) to now.
  - No burst at boundaries — the window truly "slides".
  - Best for strict "200 per any 60-second window" enforcement.
  - ✅ We chose this because email providers enforce strict per-minute limits.

ATOMICITY via Lua Script:
  - The check-and-add must be atomic: read count → decide → add member.
  - Without atomicity, two concurrent workers can both see count=199,
    both add a member, and exceed the limit.
  - Redis executes Lua scripts atomically — no other command runs between
    ZREMRANGEBYSCORE, ZCARD, and ZADD inside the script.
  - Alternative: MULTI/EXEC (Redis transactions) — but Lua is preferred
    because it's a single round-trip and supports conditional logic.

REDIS FAILURE BEHAVIOUR:
  - Our implementation uses fail-open: if Redis is unreachable, we log
    the error and allow the request through.
  - Rationale: email delivery failure is worse than a brief rate-limit
    breach during a Redis outage. Operators are alerted via the exception.
  - Alternative (fail-closed): raise an exception and reject the job.
    Use this if the rate limit is contractual/billing-sensitive.
"""

import time
import logging
import redis
from django.conf import settings

logger = logging.getLogger(__name__)

# Lua script for atomic sliding window check
# Returns 1 if allowed, 0 if rate limit exceeded
SLIDING_WINDOW_LUA = """
local key        = KEYS[1]
local now        = tonumber(ARGV[1])
local window     = tonumber(ARGV[2])
local limit      = tonumber(ARGV[3])
local unique_id  = ARGV[4]

-- Remove all entries older than the window boundary
local boundary = now - window
redis.call('ZREMRANGEBYSCORE', key, '-inf', boundary)

-- Count current members in the window
local count = redis.call('ZCARD', key)

if count < limit then
    -- Add this request with current timestamp as score
    redis.call('ZADD', key, now, unique_id)
    -- Expire the whole key after the window (cleanup)
    redis.call('EXPIRE', key, window)
    return 1   -- allowed
else
    return 0   -- rate limit exceeded
end
"""


class SlidingWindowRateLimiter:
    """
    Redis-backed sliding window rate limiter.

    Usage:
        limiter = SlidingWindowRateLimiter(limit=200, window=60)
        if limiter.is_allowed('email_queue'):
            send_email()
        else:
            # retry later
    """

    def __init__(self, limit: int = None, window: int = None):
        self.limit = limit or settings.EMAIL_RATE_LIMIT      # 200
        self.window = window or settings.EMAIL_RATE_WINDOW   # 60 seconds
        self._redis = None
        self._script = None

    @property
    def redis_client(self):
        """Lazy Redis connection — created once, reused."""
        if self._redis is None:
            self._redis = redis.from_url(settings.REDIS_URL, decode_responses=True)
        return self._redis

    def _get_script(self):
        """Register the Lua script with Redis (cached after first call)."""
        if self._script is None:
            self._script = self.redis_client.register_script(SLIDING_WINDOW_LUA)
        return self._script

    def is_allowed(self, key: str, unique_id: str = None) -> bool:
        """
        Check if a request is within the rate limit and record it if so.

        Args:
            key: The rate limit bucket name (e.g., 'email_queue')
            unique_id: Unique ID for this request (prevents duplicate counting).
                       Defaults to timestamp + counter.

        Returns:
            True if the request is allowed, False if rate limit exceeded.
        """
        try:
            now = time.time()
            if unique_id is None:
                unique_id = f"{now}-{id(object())}"

            redis_key = f"ratelimit:{key}"
            script = self._get_script()

            result = script(
                keys=[redis_key],
                args=[now, self.window, self.limit, unique_id]
            )
            return bool(result)

        except redis.RedisError as exc:
            # FAIL OPEN: Redis down → allow the request, log the error
            logger.error(
                "Rate limiter Redis error — failing open. Error: %s", exc
            )
            return True

    def current_count(self, key: str) -> int:
        """Return the current number of requests in the window (for monitoring)."""
        try:
            now = time.time()
            boundary = now - self.window
            redis_key = f"ratelimit:{key}"
            # Remove stale entries first, then count
            pipe = self.redis_client.pipeline()
            pipe.zremrangebyscore(redis_key, '-inf', boundary)
            pipe.zcard(redis_key)
            results = pipe.execute()
            return results[1]
        except redis.RedisError:
            return 0

    def reset(self, key: str):
        """Reset the rate limit counter (useful in tests)."""
        self.redis_client.delete(f"ratelimit:{key}")


# Global instance — shared across Celery workers in the same process
rate_limiter = SlidingWindowRateLimiter()
