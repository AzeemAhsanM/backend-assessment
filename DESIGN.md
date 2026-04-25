# DESIGN.md — Section 2: Rate-Limited Async Job Queue

## Problem Statement

Send transactional emails (confirmations, OTPs, alerts) where:
- Third-party provider limit: **200 emails/minute**
- Burst load: **2,000 requests in under 10 seconds** during flash sales
- Requirements: respect rate limit, retry on failure, no job loss on worker crash

---

## Architecture Decision: Celery + Redis

### Options Evaluated

#### Option A: Custom Implementation (Python threads / asyncio)
**Pros:**
- Zero dependencies
- Full control over every behaviour

**Cons:**
- Reimplements what battle-tested libraries already solve: task persistence,
  retry logic, worker supervision, distributed execution, monitoring
- No built-in visibility (no Flower dashboard)
- Loses jobs if the process crashes — no broker persistence
- Significant engineering time for marginal benefit

**Verdict: Rejected.** For a production system handling 2,000 burst jobs,
reinventing a queue is a maintenance liability.

---

#### Option B: Django Q
**Pros:**
- Pure Django — no separate broker process needed
- Simple API, good for simple background tasks
- Can use Django ORM or Redis as backend

**Cons:**
- Much smaller community than Celery (less documentation, fewer integrations)
- Retry logic is less mature (no built-in exponential backoff)
- No equivalent of Celery's `acks_late` / `reject_on_worker_lost` for SIGKILL safety
- Worker supervision is weaker (no autoscale, no concurrency tuning)
- Rate limiting requires custom code just like Celery

**Verdict: Rejected.** The SIGKILL safety requirement and retry maturity
make Django Q unsuitable here.

---

#### Option C: Celery + Redis ✅ CHOSEN
**Pros:**
- Industry standard — extensively documented, battle-tested
- `acks_late=True` + `reject_on_worker_lost=True` provides SIGKILL safety
- Native exponential backoff (`retry_backoff`, `retry_jitter`)
- `MaxRetriesExceededError` gives clean dead-letter hook
- Flower provides real-time monitoring dashboard
- Redis broker is persistent — jobs survive worker restarts
- Easily scalable: add workers with `celery -A artikate worker --concurrency=8`

**Cons:**
- Requires Redis as a separate service (acceptable — already needed for rate limiter)
- More operational overhead than Django Q (broker + workers + Flower)
- `acks_late` can cause duplicate execution if a task succeeds but the
  worker dies before sending the ACK (idempotency must be considered)

**Verdict: Chosen.** Best fit for the stated requirements.

---

## Rate Limiter Design

### Options Evaluated

#### Option A: Fixed Window (Redis INCR + EXPIRE)
```
INCR email:window:2024:01:01:14:00
EXPIRE email:window:2024:01:01:14:00 60
```
**Problem — Boundary Burst:** With limit=200/min, a client can send
200 at 14:00:59 and 200 at 14:01:01. That's 400 emails in 2 seconds
because two different window keys are involved. Unacceptable for a
strict provider rate limit.

**Verdict: Rejected** for strict enforcement scenarios.

---

#### Option B: Token Bucket (Redis DECR + TTL)
Maintains a counter that refills at a fixed rate. Allows short bursts
up to the bucket size (e.g., burst of 50, then enforces 200/min rate).

**Problem:** Email providers enforce per-minute limits, not burst+drain
limits. A token bucket that allows 50-email bursts would still violate
the provider contract. Also harder to implement correctly with TTL logic
(need to track refill time separately).

**Verdict: Rejected** — burst allowance doesn't match provider contract.

---

#### Option C: Sliding Window (Redis Sorted Set + ZREMRANGEBYSCORE) ✅ CHOSEN
```lua
ZREMRANGEBYSCORE key -inf (now - 60)   -- remove stale entries
ZCARD key                               -- count current window
ZADD key now unique_id                  -- record this request
EXPIRE key 60                           -- auto-cleanup
```

**Why chosen:**
- Truly enforces "no more than 200 in any 60-second window"
- No boundary burst problem
- Each request is a timestamped entry; old ones auto-expire
- The sliding window is the most precise enforcement strategy

**Trade-offs:**
- Higher memory use than fixed window (stores one entry per request)
- Slightly more complex than INCR+EXPIRE
- For very high traffic (millions/min), sorted set can be large —
  mitigated by TTL-based cleanup on every request

---

## Atomicity Guarantee

The check-and-add must be atomic. Without it:

```
Worker 1: ZCARD → 199  ← both see "under limit"
Worker 2: ZCARD → 199
Worker 1: ZADD  ← both add → 201 total (limit breached)
Worker 2: ZADD
```

**Solution: Lua Script**

Redis executes Lua scripts atomically. No other Redis command can
execute between the ZREMRANGEBYSCORE, ZCARD, and ZADD inside our script.

**Why Lua over MULTI/EXEC (transactions)?**
- Lua is a single network round-trip
- MULTI/EXEC requires: MULTI → commands → EXEC (3 round-trips minimum)
- Lua supports conditional logic (if count < limit then ZADD end)
- MULTI/EXEC cannot branch — all queued commands always execute

---

## SIGKILL Safety

A Celery worker killed with `kill -9` (SIGKILL) cannot run any cleanup.

**Without protection:**
1. Worker starts task → Celery sends ACK to Redis → task removed from queue
2. Worker is SIGKILL'd mid-execution
3. Task is gone from the queue — **permanently lost**

**Our protection (two settings in `settings.py`):**

```python
CELERY_TASK_ACKS_LATE = True
# Acknowledgement is sent AFTER task completion, not before.
# If worker dies, Redis still holds the unacked message.
# Another worker picks it up automatically.

CELERY_TASK_REJECT_ON_WORKER_LOST = True
# If the worker connection drops unexpectedly (SIGKILL),
# Celery sends REJECT instead of ACK, so Redis re-queues the task.
```

**Risk:** A task that always crashes the worker will loop forever.
**Mitigation:** `max_retries=5` cap + dead-letter handling in `MaxRetriesExceededError`.

**Idempotency consideration:** With `acks_late`, a task that completes
but whose worker dies before the ACK is sent will be executed twice.
For email sending, this means a duplicate email. Mitigation: check
`job.status == STATUS_SENT` at the start of the task and return early.

---

## Dead-Letter Strategy

When `MaxRetriesExceededError` is raised (all 5 retries exhausted):
1. The job's `status` is set to `STATUS_DEAD` in the `EmailJob` model
2. The error message and retry count are preserved
3. An ops alert is logged at `ERROR` level
4. The record is queryable for manual inspection/reprocessing

This ensures **no job is silently lost** — every failure is visible.

---

## Retry Strategy

```python
@shared_task(
    max_retries=5,
    retry_backoff=True,      # 2s, 4s, 8s, 16s, 32s
    retry_backoff_max=600,   # cap at 10 minutes
    retry_jitter=True,       # random spread to avoid thundering herd
)
```

**Thundering herd problem:** If 100 tasks all fail at the same time and
retry at exactly `t + 2s`, they create another spike. `retry_jitter=True`
adds a random multiplier (0.5–1.5x) to each backoff delay, spreading
retries across the window.
