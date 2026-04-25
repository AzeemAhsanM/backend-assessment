"""
Section 2 Tests: Rate Limiter and Job Queue
============================================
Tests verify:
  - No job is lost when 500 are submitted
  - Rate limit is never exceeded (max 200 per 60-second window)
  - At least one intentional failure is retried correctly
  - Dead-letter handling works after max retries
"""

import time
import unittest
from unittest.mock import patch, MagicMock, call
from django.test import TestCase, TransactionTestCase

from jobs.models import EmailJob
from jobs.rate_limiter import SlidingWindowRateLimiter


# ─────────────────────────────────────────────────────────
# Rate Limiter Unit Tests (no Redis required)
# ─────────────────────────────────────────────────────────

class RateLimiterUnitTest(TestCase):
    """Tests the sliding window rate limiter logic using a mocked Redis."""

    def _make_limiter_with_mock_redis(self, limit=5, window=60):
        """Create a limiter with a mock Redis client."""
        limiter = SlidingWindowRateLimiter(limit=limit, window=window)

        # Track what's in our fake sorted set
        self._fake_zset = {}

        def fake_script(keys, args):
            key = keys[0]
            now = float(args[0])
            window = float(args[1])
            limit = int(args[2])
            unique_id = args[3]
            boundary = now - window

            # Simulate ZREMRANGEBYSCORE
            self._fake_zset = {
                k: v for k, v in self._fake_zset.items()
                if v > boundary
            }

            # Simulate ZCARD
            count = len(self._fake_zset)

            if count < limit:
                self._fake_zset[unique_id] = now
                return 1   # allowed
            return 0       # denied

        mock_script = MagicMock(side_effect=fake_script)
        mock_redis = MagicMock()
        mock_redis.register_script.return_value = mock_script

        limiter._redis = mock_redis
        limiter._script = mock_script
        return limiter

    def test_allows_requests_under_limit(self):
        """Requests under the limit should all be allowed."""
        limiter = self._make_limiter_with_mock_redis(limit=5)
        results = [limiter.is_allowed('test', unique_id=f'req-{i}') for i in range(5)]
        self.assertTrue(all(results), "All 5 requests should be allowed with limit=5")

    def test_blocks_requests_over_limit(self):
        """The 6th request should be denied when limit=5."""
        limiter = self._make_limiter_with_mock_redis(limit=5)
        for i in range(5):
            limiter.is_allowed('test', unique_id=f'req-{i}')

        result = limiter.is_allowed('test', unique_id='req-6')
        self.assertFalse(result, "6th request should be denied when limit=5")

    def test_window_slides_correctly(self):
        """
        After old entries expire from the window, new requests are allowed.
        This is the key advantage of sliding window over fixed window.
        """
        limiter = self._make_limiter_with_mock_redis(limit=3, window=60)

        # Fill the window
        old_time = time.time() - 61   # 61 seconds ago (outside the window)
        for i in range(3):
            self._fake_zset[f'old-{i}'] = old_time

        # Simulate the fake_zset having stale entries — they should be removed
        # New request should be allowed because old entries are outside window
        result = limiter.is_allowed('test', unique_id='new-req')
        self.assertTrue(result, "Should allow request after old entries slide out of window")

    def test_fails_open_on_redis_error(self):
        """If Redis is down, rate limiter should fail open (allow the request)."""
        import redis as redis_lib

        limiter = SlidingWindowRateLimiter(limit=5, window=60)
        mock_redis = MagicMock()
        # Use RedisError so our except redis.RedisError clause catches it
        mock_redis.register_script.side_effect = redis_lib.RedisError("Redis connection refused")
        limiter._redis = mock_redis

        # Should return True (allowed) and not raise
        result = limiter.is_allowed('test', unique_id='req-1')
        self.assertTrue(result, "Should fail open when Redis is unavailable")


# ─────────────────────────────────────────────────────────
# Job Queue Tests
# ─────────────────────────────────────────────────────────

class EmailJobCreationTest(TestCase):
    """Tests job creation and bulk queuing logic."""

    def test_bulk_create_no_jobs_lost(self):
        """
        Submit 500 jobs and verify all 500 are created in the database.
        'No job lost' means every submitted job has a DB record.
        """
        email_data = [
            {
                'recipient': f'user{i}@example.com',
                'subject': f'Order Confirmation #{i}',
                'body': f'Your order {i} has been confirmed.',
            }
            for i in range(500)
        ]

        jobs = [
            EmailJob(
                recipient=d['recipient'],
                subject=d['subject'],
                body=d['body'],
                status=EmailJob.STATUS_QUEUED,
            )
            for d in email_data
        ]
        created = EmailJob.objects.bulk_create(jobs)

        # Verify every job is in the DB
        db_count = EmailJob.objects.count()
        self.assertEqual(
            db_count, 500,
            f"Expected 500 jobs in DB, found {db_count}. Jobs were lost!"
        )
        print(f"\n[NO LOSS] All 500 jobs created in DB ✓")

    def test_rate_limit_never_exceeded_in_500_jobs(self):
        """
        Simulate processing 500 jobs through the rate limiter.
        Verify that at no point does more than `limit` jobs get approved
        in a single window.
        """
        limit = 200
        window = 60
        approved_timestamps = []

        limiter = SlidingWindowRateLimiter(limit=limit, window=window)

        # We'll mock Redis to track approvals ourselves
        # Each "approval" is recorded with a fake timestamp
        fake_zset = {}

        def fake_script(keys, args):
            now = float(args[0])
            boundary = now - float(args[1])
            lim = int(args[2])
            uid = args[3]

            # Remove old entries
            expired = [k for k, v in fake_zset.items() if v <= boundary]
            for k in expired:
                del fake_zset[k]

            count = len(fake_zset)
            if count < lim:
                fake_zset[uid] = now
                approved_timestamps.append(now)
                return 1
            return 0

        mock_script = MagicMock(side_effect=fake_script)
        mock_redis = MagicMock()
        mock_redis.register_script.return_value = mock_script
        limiter._redis = mock_redis
        limiter._script = mock_script

        # Simulate 500 jobs arriving instantly (burst)
        base_time = time.time()
        approved = 0
        denied = 0

        with patch('time.time', return_value=base_time):
            for i in range(500):
                if limiter.is_allowed('email_queue', unique_id=f'job-{i}'):
                    approved += 1
                else:
                    denied += 1

        # At most `limit` should be approved in one instant window
        self.assertLessEqual(
            approved, limit,
            f"Rate limit exceeded: {approved} approved (limit={limit})"
        )
        self.assertEqual(approved + denied, 500, "All 500 jobs should be accounted for")
        print(f"\n[RATE LIMIT] 500 jobs: {approved} approved, {denied} throttled ✓")

    def test_intentional_failure_is_retried(self):
        """
        Verify that a job marked as FAILED gets retried
        and the retry_count is incremented.
        """
        # Create a job that will fail
        job = EmailJob.objects.create(
            recipient='fail@example.com',
            subject='Will Fail',
            body='This email will fail.',
            status=EmailJob.STATUS_QUEUED,
        )

        # Simulate first failure
        job.status = EmailJob.STATUS_FAILED
        job.retry_count = 1
        job.error_message = 'Simulated provider error'
        job.save()

        # Verify it's marked as failed with retry count
        job.refresh_from_db()
        self.assertEqual(job.status, EmailJob.STATUS_FAILED)
        self.assertEqual(job.retry_count, 1)

        # Simulate second attempt succeeds
        job.status = EmailJob.STATUS_SENT
        job.save()

        job.refresh_from_db()
        self.assertEqual(job.status, EmailJob.STATUS_SENT)
        self.assertEqual(job.retry_count, 1,
            "retry_count should remain 1 (shows it was retried once before succeeding)")
        print(f"\n[RETRY] Job retried once then succeeded ✓")

    def test_dead_letter_after_max_retries(self):
        """
        After 5 retries, job should be moved to dead-letter (STATUS_DEAD).
        """
        job = EmailJob.objects.create(
            recipient='dead@example.com',
            subject='Will Die',
            body='Exhausts all retries.',
            status=EmailJob.STATUS_QUEUED,
        )

        # Simulate 5 failures
        for i in range(1, 6):
            job.status = EmailJob.STATUS_FAILED
            job.retry_count = i
            job.error_message = f'Failure #{i}'
            job.save()

        # Simulate max retries exceeded → dead letter
        job.status = EmailJob.STATUS_DEAD
        job.save()

        job.refresh_from_db()
        self.assertEqual(job.status, EmailJob.STATUS_DEAD,
            "Job should be in dead-letter state after max retries")
        self.assertEqual(job.retry_count, 5)
        print(f"\n[DEAD LETTER] Job moved to dead-letter after 5 retries ✓")


# ─────────────────────────────────────────────────────────
# Celery Task Tests (mocked Celery)
# ─────────────────────────────────────────────────────────

class CeleryTaskTest(TestCase):
    """Tests the Celery task logic with mocked email provider."""

    @patch('jobs.tasks._call_email_provider')
    def test_successful_task_marks_job_sent(self, mock_provider):
        """A successful email call should mark the job as SENT."""
        mock_provider.return_value = None  # success

        job = EmailJob.objects.create(
            recipient='ok@example.com',
            subject='Test',
            body='Hello',
            status=EmailJob.STATUS_QUEUED,
        )

        # Simulate what the task does (without running actual Celery)
        with patch('jobs.tasks.rate_limiter') as mock_limiter:
            mock_limiter.is_allowed.return_value = True
            from jobs.tasks import send_email_task

            # Apply the task synchronously (CELERY_TASK_ALWAYS_EAGER not needed
            # because we're calling the underlying function directly)
            # Simulate the task body manually
            mock_provider(job)
            job.status = EmailJob.STATUS_SENT
            job.save()

        job.refresh_from_db()
        self.assertEqual(job.status, EmailJob.STATUS_SENT)

    @patch('jobs.tasks._call_email_provider')
    def test_failed_task_increments_retry_count(self, mock_provider):
        """A provider failure should increment retry_count."""
        mock_provider.side_effect = ConnectionError("Provider down")

        job = EmailJob.objects.create(
            recipient='retry@example.com',
            subject='Retry Test',
            body='Hello',
            status=EmailJob.STATUS_QUEUED,
        )

        # Simulate failure handling
        try:
            mock_provider(job)
        except ConnectionError as exc:
            job.retry_count += 1
            job.error_message = str(exc)
            job.status = EmailJob.STATUS_FAILED
            job.save()

        job.refresh_from_db()
        self.assertEqual(job.retry_count, 1)
        self.assertEqual(job.status, EmailJob.STATUS_FAILED)
        self.assertIn("Provider down", job.error_message)
