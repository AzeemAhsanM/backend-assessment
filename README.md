# Artikate Studio — Backend Developer Assessment

Python · Django · Systems Engineering

---

## Quick Start (under 5 minutes)

### Prerequisites
- Python 3.11+
- Redis running on `localhost:6379`
  - macOS: `brew install redis && brew services start redis`
  - Ubuntu: `sudo apt install redis-server && sudo systemctl start redis`
  - Docker: `docker run -d -p 6379:6379 redis:7`

### Setup

```bash
# 1. Clone the repository
git clone <your-repo-url>
cd artikate_assessment

# 2. Create virtual environment
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Apply migrations
python manage.py migrate

# 5. Seed test data (creates users, orders, tenants)
python manage.py seed_data

# 6. Run the development server
python manage.py runserver
```

### Run All Tests

```bash
python manage.py test tests --verbosity=2
```

All tests run without a live Redis (unit tests use mocks).

---

## Project Structure

```
artikate_assessment/
├── artikate/
│   ├── settings.py          # Django + Celery config
│   ├── celery.py            # Celery app init
│   └── urls.py
│
├── orders/                  # Section 1: N+1 query demo
│   ├── models.py            # Customer, Product, Order, OrderItem
│   ├── views.py             # Broken view + Fixed view (with comments)
│   └── management/
│       └── commands/
│           └── seed_data.py
│
├── jobs/                    # Section 2: Async job queue
│   ├── models.py            # EmailJob (dead-letter store)
│   ├── rate_limiter.py      # Sliding window rate limiter (Lua + Redis)
│   ├── tasks.py             # Celery tasks with retry + dead-letter
│   └── views.py             # Queue API endpoints
│
├── tenants/                 # Section 3: Multi-tenant isolation
│   ├── models.py            # Tenant, Order (with TenantManager)
│   ├── managers.py          # TenantManager (auto-scoped queryset)
│   ├── middleware.py        # TenantMiddleware (subdomain / header)
│   └── context.py          # ContextVar-based tenant storage
│
├── tests/
│   ├── test_section1_orders.py   # N+1 query count assertions
│   ├── test_section2_queue.py    # Rate limiter + job queue tests
│   └── test_section3_tenants.py  # Tenant isolation tests
│
├── DESIGN.md                # Section 2 architecture decisions
├── ANSWERS.md               # Written answers for all sections
├── README.md                # This file
└── requirements.txt
```

---

## Section 1: Diagnose a Broken System

### Endpoints

| Endpoint | Description |
|---|---|
| `GET /api/orders/summary/broken/<user_id>/` | Broken view — triggers N+1 queries |
| `GET /api/orders/summary/<user_id>/` | Fixed view — 3 queries regardless of order count |
| `GET /api/orders/stats/<user_id>/` | Aggregate stats using DB-level aggregation |

### View the Profiler

1. Start the server: `python manage.py runserver`
2. Hit the endpoint a few times (silk records requests)
3. Open `http://localhost:8000/silk/` to see query counts per request
4. Compare `orders_summary_BROKEN` vs `orders_summary_FIXED`

After `seed_data`, use `user_id=1` (the seeded `heavyuser`).

**Expected results:**

| View | Orders | Query Count |
|---|---|---|
| Broken | 250 | ~500+ queries |
| Fixed | 250 | 3 queries |
| Fixed | 500 | 3 queries (same — O(1)) |

### Run Section 1 Tests

```bash
python manage.py test tests.test_section1_orders --verbosity=2
```

---

## Section 2: Rate-Limited Async Job Queue

### Running Celery (requires Redis)

Open two terminal tabs:

```bash
# Tab 1: Django server
python manage.py runserver

# Tab 2: Celery worker
celery -A artikate worker --loglevel=info --concurrency=4
```

### Queue Emails via API

```bash
# Queue 10 emails
curl -X POST http://localhost:8000/api/jobs/queue/ \
  -H "Content-Type: application/json" \
  -d '{
    "emails": [
      {"recipient": "a@example.com", "subject": "Test", "body": "Hello"},
      {"recipient": "b@example.com", "subject": "Test", "body": "Hello"}
    ]
  }'

# Check job status
curl http://localhost:8000/api/jobs/status/
```

### Rate Limiter

- Limit: **200 emails per minute** (configurable in `settings.py`)
- Algorithm: **Sliding window** with Redis sorted set + Lua script (atomic)
- No `time.sleep()` — rate-limited tasks are re-queued with `countdown=1`

### SIGKILL Safety

```python
CELERY_TASK_ACKS_LATE = True           # ACK only after task completes
CELERY_TASK_REJECT_ON_WORKER_LOST = True  # Re-queue on worker crash
```

### Run Section 2 Tests

```bash
python manage.py test tests.test_section2_queue --verbosity=2
```

---

## Section 3: Multi-Tenant Data Isolation

### How It Works

Every request sets the current tenant via middleware. `Order.objects.all()`
automatically filters to that tenant — no developer action required.

**Set tenant via header:**
```bash
# Get only Tenant 1's orders
curl http://localhost:8000/api/orders/ -H "X-Tenant-ID: 1"

# Get only Tenant 2's orders  
curl http://localhost:8000/api/orders/ -H "X-Tenant-ID: 2"
```

**Set tenant via subdomain** (requires local DNS or `/etc/hosts`):
```
acme.localhost:8000  → Tenant with subdomain='acme'
beta.localhost:8000  → Tenant with subdomain='beta'
```

### Async Safety

We use `contextvars.ContextVar` (not `threading.local`) for tenant storage:
- Safe for async Django (ASGI) — each coroutine/Task gets its own context copy
- Safe for `sync_to_async` — Django copies the context into thread pool workers
- Thread-local would cause silent cross-tenant data leaks in async views

### Run Section 3 Tests

```bash
python manage.py test tests.test_section3_tenants --verbosity=2
```

---

## Section 4: Architecture Review

See `ANSWERS.md` for written answers to:
- **Question A:** Django Admin performance (3 root causes + fixes)
- **Question B:** Offset vs cursor pagination trade-offs

---

## Architecture Decisions

Full trade-off analysis in `DESIGN.md`, covering:
- Why Celery + Redis over Django Q or custom implementation
- Why sliding window rate limiting over token bucket or fixed window
- Atomicity via Lua script vs MULTI/EXEC
- Redis failure behaviour (fail-open rationale)
- SIGKILL safety with `acks_late` and `reject_on_worker_lost`
