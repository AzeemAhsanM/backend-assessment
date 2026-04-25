"""
Section 2: Celery Tasks — Email Queue with Rate Limiting
"""

import logging
import random
from celery import shared_task
from celery.exceptions import MaxRetriesExceededError

from .rate_limiter import rate_limiter
from .models import EmailJob

logger = logging.getLogger(__name__)

RATE_LIMIT_KEY = 'email_queue'


@shared_task(
    bind=True,                         # gives access to self (the task instance)
    max_retries=5,                     # after 5 failures → dead letter
    retry_backoff=True,               # exponential backoff: 2, 4, 8, 16, 32 seconds
    retry_backoff_max=600,            # never wait more than 10 minutes
    retry_jitter=True,                # random jitter to avoid thundering herd
    acks_late=True,                   # only ack after completion (SIGKILL safety)
    reject_on_worker_lost=True,       # re-queue if worker dies unexpectedly
    name='jobs.send_email',
)
def send_email_task(self, job_id: int):
    """
    Send a single transactional email, respecting the rate limit.

    Flow:
      1. Load job from DB
      2. Check rate limiter (sliding window via Redis Lua script)
      3. If rate-limited → retry with backoff (no sleep, just re-queue)
      4. If allowed → call email provider
      5. On provider failure → retry with exponential backoff
      6. After max_retries → mark as dead letter in DB
    """
    try:
        job = EmailJob.objects.get(id=job_id)
    except EmailJob.DoesNotExist:
        logger.error("EmailJob %d not found — dropping task", job_id)
        return  # Don't retry; the record is gone

    # ── Step 1: Rate limit check ──────────────────────────────────
    # We pass job_id as unique_id so re-queued retries don't double-count
    if not rate_limiter.is_allowed(RATE_LIMIT_KEY, unique_id=f"job-{job_id}"):
        logger.info(
            "Rate limit reached — re-queuing job %d (retry %d)",
            job_id, self.request.retries
        )
        # countdown=1 means retry in 1 second — the rate limiter will
        # allow it once the sliding window has space.
        # We do NOT use time.sleep() — that blocks the worker thread.
        raise self.retry(countdown=1)

    # ── Step 2: Send the email ────────────────────────────────────
    try:
        _call_email_provider(job)

        job.status = EmailJob.STATUS_SENT
        job.save(update_fields=['status', 'updated_at'])
        logger.info("Email sent successfully — job %d", job_id)

    except Exception as exc:
        job.retry_count += 1
        job.error_message = str(exc)
        job.status = EmailJob.STATUS_FAILED
        job.save(update_fields=['status', 'retry_count', 'error_message', 'updated_at'])

        try:
            # Re-raise to Celery with exponential backoff
            raise self.retry(exc=exc)
        except MaxRetriesExceededError:
            # ── Dead Letter Handling ──────────────────────────────
            # All retries exhausted. Mark as dead so ops team can inspect.
            job.status = EmailJob.STATUS_DEAD
            job.save(update_fields=['status', 'updated_at'])
            logger.error(
                "Job %d permanently failed after %d retries. "
                "Moved to dead letter. Last error: %s",
                job_id, self.max_retries, exc
            )


def _call_email_provider(job: EmailJob):
    """
    Simulates calling a third-party email provider (e.g. SendGrid, SES).

    In production: replace with actual HTTP call to provider API.
    Here we simulate:
      - 10% of jobs fail permanently (provider rejects)
      - We raise an exception so Celery retry logic is exercised
    """
    # Simulate a transient failure for testing retry logic
    if getattr(job, '_force_fail', False) or (job.id and job.id % 10 == 0):
        raise ConnectionError(f"Simulated provider error for job {job.id}")

    # In production:
    # import sendgrid
    # sg = sendgrid.SendGridAPIClient(api_key=settings.SENDGRID_API_KEY)
    # sg.client.mail.send.post(request_body={...})
    logger.debug("Email delivered to %s — subject: %s", job.recipient, job.subject)


@shared_task(name='jobs.batch_queue_emails')
def batch_queue_emails(email_data_list: list):
    """
    Accepts a list of email dicts and creates EmailJob records + queues tasks.
    Used for flash-sale bursts: submit 2000 jobs at once, queue handles pacing.

    Args:
        email_data_list: [{'recipient': ..., 'subject': ..., 'body': ...}, ...]
    """
    jobs = [
        EmailJob(
            recipient=data['recipient'],
            subject=data['subject'],
            body=data['body'],
            status=EmailJob.STATUS_QUEUED,
        )
        for data in email_data_list
    ]
    # Bulk create is a single INSERT — efficient for 2000 records
    created = EmailJob.objects.bulk_create(jobs)

    # Queue each job as a Celery task
    for job in created:
        task = send_email_task.delay(job.id)
        EmailJob.objects.filter(id=job.id).update(celery_task_id=task.id)

    logger.info("Queued %d email jobs", len(created))
    return len(created)
