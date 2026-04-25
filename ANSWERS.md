# ANSWERS.md — Artikate Studio Backend Assessment

---

## Section 1: Diagnose a Broken System

### Incident Investigation Log

**T+0 min — Alert received:** `/api/orders/summary/` timing out (>30s) for users with 200+ orders.

**T+1 min — Check recent deployments:** Git log and CI/CD records show no changes to
`orders/views.py`. Ruled out view-level code regression.

**T+2 min — Check infrastructure:** Server CPU, memory, disk I/O — all normal.
No database server restarts. Ruled out infra failure.

**T+3 min — Check database slow query log:** Found a massive volume of repeated
single-row SELECT queries against `orders_customer` and `auth_user`:
```
SELECT * FROM orders_customer WHERE id = 42;   -- repeated 200+ times
SELECT * FROM auth_user WHERE id = 7;           -- repeated 200+ times
```
The repetition count matches the number of orders per user. This is the
**N+1 query signature**.

**T+5 min — Profile with django-silk:** Installed `django-silk`, hit the endpoint.
Silk shows 403 queries for a user with 200 orders:
- 1 query: `SELECT * FROM orders_order WHERE customer__user_id = ?`
- 200 queries: `SELECT * FROM orders_customer WHERE id = ?` (one per order)
- 200 queries: `SELECT * FROM orders_orderitem WHERE order_id = ?` (one per order)
- 2 misc queries (session, silk overhead)

**T+7 min — Root cause confirmed:** N+1 query problem in the view's serialization loop.
Each iteration accesses `order.customer.user.username` — a related object
not loaded in the initial queryset. Django's ORM lazy-loads this on first access,
firing a fresh SQL query per order.

### Root Cause: N+1 Query Problem

**Category:** N+1 Query / Missing `select_related`

**Why it appeared now without a code change:** The deployment likely included a
database migration or data pipeline that changed data characteristics — for example,
an archiving job that previously excluded old orders was disabled, increasing the
average orders-per-user count past the timeout threshold. The bug was always there;
the new data volume exposed it.

**Why the fix works at the ORM/database level:**

`select_related('customer__user')` generates a SQL `INNER JOIN`:
```sql
SELECT orders_order.*, orders_customer.*, auth_user.*
FROM orders_order
INNER JOIN orders_customer ON orders_order.customer_id = orders_customer.id
INNER JOIN auth_user ON orders_customer.user_id = auth_user.id
WHERE auth_user.id = 7;
```
All related data is returned in a single round-trip. Django caches it on
the ORM instance — `order.customer.user.username` reads from Python memory,
never touching the database again.

`prefetch_related('items__product')` runs a second query:
```sql
SELECT * FROM orders_orderitem WHERE order_id IN (1, 2, 3, ... 200);
SELECT * FROM orders_product WHERE id IN (all product ids);
```
Django maps items to their orders in Python. Result: 2 queries for all items
across all orders, regardless of count.

**Query count before fix (200 orders):** ~403 queries
**Query count after fix (200 orders):** 3 queries

See `orders/views.py` for the broken and fixed implementations side-by-side,
and `tests/test_section1_orders.py` for the query count assertions.

---

## Section 2: Rate-Limited Async Job Queue

### What happens to in-flight tasks if the Celery worker is SIGKILL'd?

`SIGKILL` is an unblockable OS-level signal — the process is terminated
immediately with no opportunity to run cleanup handlers (no `finally` blocks,
no signal handlers, no atexit functions).

**Default Celery behaviour (without our settings):**
1. Worker receives task from Redis
2. Celery immediately sends an `ACK` to the broker — task is removed from queue
3. Worker is SIGKILL'd mid-execution
4. Task is permanently lost — no record in Redis, no retry

**Our implementation's protection:**

`CELERY_TASK_ACKS_LATE = True` (in `settings.py`, also set per-task with `acks_late=True`)

This delays acknowledgement until after the task function returns. The task
stays in the Redis queue in an "unacknowledged" state during execution. If
the worker process dies, Redis sees no ACK and automatically re-delivers
the task to the next available worker.

`CELERY_TASK_REJECT_ON_WORKER_LOST = True`

When the worker's connection to Redis drops unexpectedly (as it does on
SIGKILL), Celery sends a `REJECT` message rather than an `ACK`, signalling
Redis to immediately re-queue the task rather than waiting for a timeout.

**Duplicate execution risk:** With `acks_late`, if a task completes but the
worker dies in the milliseconds before the ACK is sent, the task will execute
twice. For email sending this means a duplicate email. We mitigate this by
checking `job.status == STATUS_SENT` at the start of `send_email_task` and
returning early if already sent (idempotency guard).

See `jobs/tasks.py` and `artikate/settings.py` for implementation.

---

## Section 3: Multi-Tenant Data Isolation

### Failure modes of thread-local tenant scoping in async Django views

`threading.local()` stores a separate value per OS thread. In synchronous
Django (WSGI), each HTTP request runs in its own dedicated thread from
the worker pool. Thread-local values are therefore request-scoped — correct.

In async Django (ASGI), this assumption breaks in two ways:

**Problem 1 — Multiple coroutines on one thread:**
Django's async views run as coroutines scheduled on an asyncio event loop.
Multiple coroutines can be active on the same OS thread concurrently (via
`await` suspensions). If coroutine A sets `threading.local().tenant = TenantA`
and then awaits, coroutine B (on the same thread) reads `threading.local().tenant`
and gets `TenantA` — the wrong tenant. This is a silent data breach with no
exception raised.

**Problem 2 — Thread pool contamination:**
Django's `sync_to_async` wrapper runs synchronous code in a thread pool.
Thread-locals set in the async context are not visible in those worker threads
(different thread), and thread-locals set inside the thread pool can leak to
the next task that reuses that thread.

**The fix: `contextvars.ContextVar`**

Python's `contextvars` module (PEP 567) is coroutine-aware. Each `asyncio.Task`
(which wraps each async view invocation) gets its own **copy** of the context.
Setting a `ContextVar` in one coroutine does not affect other concurrently
running coroutines, even if they share the same OS thread.

Our implementation already uses `ContextVar` in `tenants/context.py`:
```python
_current_tenant: ContextVar[Optional[object]] = ContextVar(
    '_current_tenant', default=None
)
```

This is safe for:
- Synchronous views (Django creates a new context per thread)
- Async views (asyncio creates a new context per Task)
- `sync_to_async` (Django copies the current context into the thread pool worker)

The cleanup with `token = var.set(value)` / `var.reset(token)` in the
middleware `finally` block ensures the context is restored to its previous
state after each request, preventing leakage across requests.

---

## Section 4: Architecture Review

### Question A — Django Admin Performance (500,000+ records)

**Root Cause 1: Missing `list_select_related` → N+1 in list view**

The Django admin list view renders a table row per record. If any
`list_display` field accesses a related model (e.g., `order.customer.name`),
the admin fires one query per row — 500,000 queries for 500,000 records.
Fix: set `list_select_related = ['customer__user']` on `ModelAdmin`. Django
adds a `SELECT ... JOIN` to the list queryset, loading related data in one
query. This alone can reduce load time from minutes to milliseconds.

**Root Cause 2: Expensive `COUNT(*)` from `show_full_result_count`**

By default, Django admin runs `SELECT COUNT(*) FROM table` (with all active
filters applied) to display the total record count ("500,000 results"). On a
table with 500,000 rows and a complex filter, this full-table scan can take
several seconds even with a PK index, because the PK index doesn't help a
`COUNT(*)` with `WHERE` clauses on non-indexed columns.
Fix: set `show_full_result_count = False` on `ModelAdmin`. Django displays
"500,000+ results" without the expensive count query.

**Root Cause 3: Unindexed `list_filter` or `search_fields` columns**

Admin `list_filter` generates `WHERE status = 'pending'` queries. If `status`
has no index, this is a full table scan on 500,000 rows.
`search_fields = ['customer__user__email']` generates `LIKE '%@gmail.com%'`
queries — also a full scan because `LIKE '%prefix'` can't use B-tree indexes.
Fix: add `db_index=True` on filtered fields (for exact matches) or use
`SearchVectorField` + `GIN` index in PostgreSQL for full-text search.
Replace `LIKE` search with `django.contrib.postgres.search.SearchVector`.

---

### Question B — Pagination Trade-offs

**Offset-based pagination (`LIMIT x OFFSET y`)**

Offset pagination is simple to implement and supports random page access
("jump to page 50"). However it has two serious problems at scale.

First, **database scan cost**: `SELECT * FROM orders LIMIT 20 OFFSET 49980`
requires the database to read and discard 49,980 rows before returning 20.
PostgreSQL must traverse the index from the beginning every time. At 500,000
rows, deep pages can take seconds even with an index.

Second, **mutation instability**: if a record is inserted or deleted while
a mobile user is scrolling, the offset shifts. Page 3 might repeat a record
from page 2, or silently skip one. For infinite scroll this is a poor UX
and a data consistency issue — the user may never see orders inserted during
their scroll session.

**Cursor-based pagination**

Cursor pagination uses a stable pointer — typically the last-seen primary
key or a `(timestamp, id)` tuple — encoded as an opaque token:
`SELECT * FROM orders WHERE id > :last_id ORDER BY id LIMIT 20`.

The database uses the B-tree index to jump directly to `last_id` with O(log n)
cost regardless of how deep the page is. There is no scan of discarded rows.

Under mutation, the cursor is stable: new records inserted after the current
position appear on the next page; deleted records simply don't appear.
Neither causes duplicates or skips.

The trade-off: you cannot jump to an arbitrary page ("show me page 47").
Implementing "previous page" also requires storing both directions of the
cursor. Sorting by non-unique columns (e.g., `status`) requires a composite
cursor `(status, id)` to break ties.

**When to choose which:**
- Cursor for mobile infinite scroll, large datasets, any live data feed
- Offset for admin reporting interfaces with low record counts, or when
  random page access is a product requirement

---

### Question C — File Upload Security (5 Attack Vectors)

**1. Malicious file type (polyglot files)**
An attacker uploads a file with a `.jpg` extension that is actually a PHP
script or executable. Checking the extension alone is trivially bypassed.
Mitigation: use `python-magic` to read the file's actual MIME type from its
binary header (magic bytes) — completely independent of the filename.
Whitelist allowed MIME types (`image/jpeg`, `image/png`, `application/pdf`)
and reject everything else. Never rely on `request.FILES['file'].content_type`
— this value comes from the browser and is attacker-controlled.

**2. Path traversal (directory traversal)**
An attacker uploads a file named `../../etc/passwd` or `../settings.py`.
If the server naively joins the upload directory with the filename, it may
write outside the intended directory.
Mitigation: always call `os.path.basename(file.name)` to strip directory
components. Better still, generate a UUID-based filename server-side and
ignore the client-supplied name entirely: `filename = f"{uuid.uuid4()}{ext}"`.

**3. Denial of service via oversized uploads (zip bombs)**
An attacker uploads a 1KB zip file that expands to 1GB when decompressed,
exhausting disk or memory.
Mitigation: set `DATA_UPLOAD_MAX_MEMORY_SIZE` in Django settings (default 2.5MB)
to reject in-memory uploads over the limit. For streaming uploads, check
`request.FILES['file'].size` before processing. For archives, set a
decompressed-size limit and abort decompression if exceeded.

**4. Stored XSS via SVG or HTML file uploads**
An SVG file is valid XML that can contain `<script>` tags. If the server
serves the uploaded SVG with `Content-Type: image/svg+xml`, a browser
executes the JavaScript in the origin of your application — full XSS.
Mitigation: never serve user-uploaded files from your application's domain.
If you must handle SVGs, sanitize them with `defusedxml` to strip script tags
before storage. Serve all user content from a separate domain or object
storage (S3 with its own domain) so scripts cannot access your app's cookies.

**5. Server-Side Request Forgery (SSRF) via file URL references**
Some upload endpoints accept a URL to fetch a file from (e.g., "import from URL").
An attacker provides `http://169.254.169.254/latest/meta-data/` (AWS metadata)
or `http://localhost:6379/` (internal Redis), causing the server to fetch and
potentially expose internal resources.
Mitigation at the Django layer: maintain an explicit allowlist of permitted
domains for URL-based imports. Use `urllib.parse.urlparse` to extract the
hostname and check it against the allowlist before any HTTP request. Reject
all private IP ranges (`10.x`, `172.16.x`, `192.168.x`, `127.x`, `169.254.x`)
using Python's `ipaddress` module.
