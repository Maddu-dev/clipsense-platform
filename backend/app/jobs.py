import logging
import uuid
from datetime import timedelta

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .models import (
    JobAttempt,
    MediaAsset,
    ProcessingJob,
    StageCheckpoint,
    utcnow,
)

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = ("leased", "transcribing", "summarizing", "indexing")
TERMINAL_STATUSES = ("ready", "dead_letter")
VALID_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"leased", "dead_letter", "failed"},
    "leased": {"transcribing", "queued", "failed", "dead_letter"},
    "transcribing": {"summarizing", "queued", "failed", "dead_letter"},
    "summarizing": {"indexing", "queued", "failed", "dead_letter"},
    "indexing": {"ready", "queued", "failed", "dead_letter"},
    "failed": {"queued"},
    "ready": set(),
    "dead_letter": {"queued"},
}


class InvalidTransitionError(ValueError):
    pass


class LeaseLostError(RuntimeError):
    """A worker attempted a state-changing write on a job whose lease it no longer holds."""


def ensure_transition(current: str, target: str) -> None:
    if target not in VALID_TRANSITIONS.get(current, set()):
        raise InvalidTransitionError(f"Invalid job transition: {current} -> {target}")


def backoff_seconds(attempt: int, base: float = 2.0, cap: float = 120.0) -> float:
    return min(cap, base * (2 ** max(0, attempt - 1)))


def sanitize_error(exc: Exception | str) -> str:
    raw = str(exc) if not isinstance(exc, str) else exc
    for token in ("password=", "postgresql://", "redis://", "aws_secret", "AKIA"):
        if token.lower() in raw.lower():
            return "Processing failed due to an internal configuration or storage error."
    return raw[:500] if raw else "Processing failed."


async def get_or_create_job(
    db: AsyncSession,
    media_id: uuid.UUID,
    idempotency_key: str,
    max_attempts: int | None = None,
) -> tuple[ProcessingJob, bool]:
    """Atomically create-or-return the job for an idempotency key.

    A single INSERT ... ON CONFLICT makes concurrent confirms with the same key
    safe: exactly one row is ever created, duplicate requests read it back.
    """
    settings = get_settings()
    stmt = (
        pg_insert(ProcessingJob)
        .values(
            media_id=media_id,
            idempotency_key=idempotency_key,
            status="queued",
            max_attempts=max_attempts or settings.max_attempts,
        )
        .on_conflict_do_nothing(constraint="uq_processing_jobs_idempotency_key")
        .returning(ProcessingJob)
    )
    job = (await db.execute(stmt)).scalar_one_or_none()
    if job is None:
        job = await db.scalar(
            select(ProcessingJob).where(ProcessingJob.idempotency_key == idempotency_key)
        )
        if job is None:  # pragma: no cover - defensive
            raise RuntimeError("Failed to create or fetch job for idempotency key.")
        return job, False
    media = await db.get(MediaAsset, media_id)
    if media is not None:
        media.status = "queued"
    await db.flush()
    return job, True


async def try_lease_job(
    db: AsyncSession, job_id: uuid.UUID, worker_id: str, lease_seconds: int
) -> tuple[ProcessingJob, JobAttempt] | None:
    """Atomically lease a job if it is queued or its previous lease has expired.

    Duplicate Redis deliveries for an already-leased or completed job update 0 rows
    and are safely ignored without creating duplicate attempts or results.
    """
    settings = get_settings()
    now = utcnow()
    lease_until = now + timedelta(seconds=lease_seconds)
    stmt = (
        update(ProcessingJob)
        .where(
            ProcessingJob.id == job_id,
            or_(
                and_(
                    ProcessingJob.status == "queued",
                    or_(
                        ProcessingJob.next_retry_at.is_(None),
                        ProcessingJob.next_retry_at <= now,
                    ),
                ),
                and_(
                    ProcessingJob.status.in_(ACTIVE_STATUSES),
                    ProcessingJob.lease_expires_at < now,
                ),
            ),
        )
        .values(
            status="leased",
            lease_owner=worker_id,
            lease_expires_at=lease_until,
            heartbeat_at=now,
            attempt_count=ProcessingJob.attempt_count + 1,
            started_at=func.coalesce(ProcessingJob.started_at, now),
            error_message=None,
            next_retry_at=None,
            version=ProcessingJob.version + 1,
            updated_at=now,
        )
        .returning(ProcessingJob)
    )
    job = (await db.execute(stmt)).scalar_one_or_none()
    if job is None:
        await db.rollback()
        return None
    attempt = JobAttempt(
        job_id=job.id,
        attempt_number=job.attempt_count,
        worker_id=worker_id,
        worker_version=settings.worker_version,
        status="running",
        started_at=now,
    )
    db.add(attempt)
    media = await db.get(MediaAsset, job.media_id)
    if media is not None:
        media.status = "transcribing"
    await db.commit()
    return job, attempt


async def transition_job(
    db: AsyncSession,
    job: ProcessingJob,
    target: str,
    media_status: str | None = None,
    worker_id: str | None = None,
) -> None:
    ensure_transition(job.status, target)
    if worker_id is not None and job.lease_owner != worker_id:
        raise InvalidTransitionError(f"Worker {worker_id} does not hold lease on job {job.id}")
    now = utcnow()
    job.status = target
    job.current_stage = None if target in ("queued", "ready", "failed", "dead_letter") else target
    job.version += 1
    job.updated_at = now
    if target == "ready":
        job.completed_at = now
        job.lease_owner = None
        job.lease_expires_at = None
    elif target == "queued":
        job.lease_owner = None
        job.lease_expires_at = None
        job.heartbeat_at = None
    media = await db.get(MediaAsset, job.media_id)
    if media is not None and media_status is not None:
        media.status = media_status
    await db.flush()


async def heartbeat(
    db: AsyncSession, job_id: uuid.UUID, worker_id: str, lease_seconds: int
) -> bool:
    now = utcnow()
    stmt = (
        update(ProcessingJob)
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.lease_owner == worker_id,
            # Strict expiry: a heartbeat must never resurrect an already-expired
            # lease — only an extension of a still-live lease is allowed.
            ProcessingJob.lease_expires_at > now,
            ProcessingJob.status.in_(ACTIVE_STATUSES),
        )
        .values(
            heartbeat_at=now,
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            updated_at=now,
        )
    )
    result = await db.execute(stmt)
    await db.commit()
    return (result.rowcount or 0) > 0


async def save_checkpoint(
    db: AsyncSession,
    job_id: uuid.UUID,
    stage: str,
    payload: dict,
    artifact_uri: str | None = None,
) -> None:
    stmt = (
        pg_insert(StageCheckpoint)
        .values(job_id=job_id, stage=stage, payload=payload, artifact_uri=artifact_uri)
        .on_conflict_do_update(
            constraint="uq_checkpoint_job_stage",
            set_={"payload": payload, "artifact_uri": artifact_uri, "created_at": utcnow()},
        )
    )
    await db.execute(stmt)
    await db.flush()


async def complete_attempt(
    db: AsyncSession,
    job: ProcessingJob,
    attempt: JobAttempt,
    durations_ms: dict[str, float],
) -> None:
    now = utcnow()
    attempt.status = "succeeded"
    attempt.finished_at = now
    attempt.stage_durations_ms = durations_ms
    await transition_job(db, job, "ready", media_status="ready", worker_id=job.lease_owner)
    await db.commit()


async def fail_attempt(
    db: AsyncSession,
    job: ProcessingJob,
    attempt: JobAttempt,
    error: Exception | str,
    retryable: bool = True,
    durations_ms: dict[str, float] | None = None,
) -> str:
    """Record failure and either schedule a retry with backoff or dead-letter the job."""
    now = utcnow()
    message = sanitize_error(error)
    attempt.status = "failed"
    attempt.error_message = message
    attempt.finished_at = now
    if durations_ms:
        attempt.stage_durations_ms = durations_ms

    job.failure_count += 1
    exhausted = (not retryable) or job.failure_count >= job.max_attempts
    job.error_message = message
    job.lease_owner = None
    job.lease_expires_at = None
    job.heartbeat_at = None
    job.version += 1
    job.updated_at = now

    if exhausted:
        ensure_transition(job.status, "dead_letter")
        job.status = "dead_letter"
        job.current_stage = None
        job.completed_at = now
        media = await db.get(MediaAsset, job.media_id)
        if media is not None:
            media.status = "failed"
        await db.commit()
        return "dead_letter"

    delay = backoff_seconds(job.failure_count)
    ensure_transition(job.status, "queued")
    job.status = "queued"
    job.current_stage = None
    job.next_retry_at = now + timedelta(seconds=delay)
    await db.commit()
    logger.info("Job %s scheduled for retry in %.1fs after failure %s", job.id, delay, job.failure_count)
    return "retry"


async def release_job_lease(db: AsyncSession, job: ProcessingJob, attempt: JobAttempt) -> None:
    """Graceful shutdown: return job to queue immediately without counting as a failed attempt."""
    now = utcnow()
    attempt.status = "released"
    attempt.finished_at = now
    job.status = "queued"
    job.current_stage = None
    job.lease_owner = None
    job.lease_expires_at = None
    job.heartbeat_at = None
    job.next_retry_at = None
    job.version += 1
    job.updated_at = now
    media = await db.get(MediaAsset, job.media_id)
    if media is not None:
        media.status = "queued"
    await db.commit()


async def fenced_guard(
    db: AsyncSession, job_id, worker_id: str, attempt_number: int
) -> None:
    """Verify a worker still owns this exact attempt before it commits state.

    Updates 0 rows (raising LeaseLostError) once the lease has been taken over by
    another worker or the reconciler, so a zombie worker can never commit results
    for an attempt it no longer owns.
    """
    now = utcnow()
    stmt = (
        update(ProcessingJob)
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.lease_owner == worker_id,
            ProcessingJob.attempt_count == attempt_number,
            ProcessingJob.status.in_(ACTIVE_STATUSES),
        )
        .values(heartbeat_at=now, updated_at=now)
    )
    result = await db.execute(stmt)
    if (result.rowcount or 0) == 0:
        raise LeaseLostError(
            f"Worker {worker_id} no longer holds lease on job {job_id} "
            f"attempt {attempt_number}; refusing to commit."
        )


async def fenced_checkpoint(
    db: AsyncSession,
    job: ProcessingJob,
    attempt: JobAttempt,
    stage: str,
    payload: dict,
    artifact_uri: str | None = None,
) -> None:
    await fenced_guard(db, job.id, attempt.worker_id, attempt.attempt_number)
    await save_checkpoint(db, job.id, stage, payload, artifact_uri=artifact_uri)


async def fenced_complete_attempt(
    db: AsyncSession,
    job: ProcessingJob,
    attempt: JobAttempt,
    durations_ms: dict[str, float],
) -> None:
    await fenced_guard(db, job.id, attempt.worker_id, attempt.attempt_number)
    await complete_attempt(db, job, attempt, durations_ms)


async def fenced_fail_attempt(
    db: AsyncSession,
    job: ProcessingJob,
    attempt: JobAttempt,
    error: Exception | str,
    retryable: bool = True,
    durations_ms: dict[str, float] | None = None,
) -> str:
    await fenced_guard(db, job.id, attempt.worker_id, attempt.attempt_number)
    return await fail_attempt(
        db, job, attempt, error, retryable=retryable, durations_ms=durations_ms
    )


async def fenced_release_job_lease(
    db: AsyncSession, job: ProcessingJob, attempt: JobAttempt
) -> None:
    await fenced_guard(db, job.id, attempt.worker_id, attempt.attempt_number)
    await release_job_lease(db, job, attempt)


async def reconcile_jobs(db: AsyncSession) -> dict[str, int]:
    """Recover abandoned leases and jobs stuck in queued/running states."""
    now = utcnow()
    stats = {"expired_recovered": 0, "dead_lettered": 0, "stale_requeued": 0}

    expired = (
        await db.execute(
            select(ProcessingJob)
            .where(
                ProcessingJob.status.in_(ACTIVE_STATUSES),
                ProcessingJob.lease_expires_at < now,
            )
            .with_for_update(skip_locked=True)
        )
    ).scalars().all()

    for job in expired:
        attempt = await db.scalar(
            select(JobAttempt).where(
                JobAttempt.job_id == job.id,
                JobAttempt.attempt_number == job.attempt_count,
                JobAttempt.status == "running",
            )
        )
        if attempt is not None:
            attempt.status = "abandoned"
            attempt.finished_at = now
            attempt.error_message = "Worker lease expired; job recovered by reconciler."
        job.error_message = "Worker lease expired; recovering job."
        job.lease_owner = None
        job.lease_expires_at = None
        job.heartbeat_at = None
        job.version += 1
        job.updated_at = now
        job.failure_count += 1
        if job.failure_count >= job.max_attempts:
            job.status = "dead_letter"
            job.current_stage = None
            job.completed_at = now
            media = await db.get(MediaAsset, job.media_id)
            if media is not None:
                media.status = "failed"
            stats["dead_lettered"] += 1
        else:
            delay = backoff_seconds(job.failure_count)
            job.status = "queued"
            job.current_stage = None
            job.next_retry_at = now + timedelta(seconds=delay)
            media = await db.get(MediaAsset, job.media_id)
            if media is not None:
                media.status = "queued"
            stats["expired_recovered"] += 1

    # Jobs sitting in 'queued' with no active lease that still need publishing:
    #  - due retries (next_retry_at has passed): publish on schedule, no cutoff,
    #    so backoff timing is honored even for recently-failed jobs
    #  - orphans (next_retry_at NULL, untouched for a while): crash between the
    #    DB commit and the Redis enqueue; the cutoff avoids racing the enqueue
    stale_cutoff = now - timedelta(seconds=30)
    stale = (
        await db.execute(
            select(ProcessingJob.id).where(
                ProcessingJob.status == "queued",
                ProcessingJob.lease_owner.is_(None),
                or_(
                    ProcessingJob.next_retry_at <= now,
                    and_(
                        ProcessingJob.next_retry_at.is_(None),
                        ProcessingJob.updated_at < stale_cutoff,
                    ),
                ),
            )
        )
    ).scalars().all()
    stats["stale_requeued"] = len(stale)
    await db.commit()
    return {**stats, "stale_job_ids": [str(j) for j in stale]}  # type: ignore[dict-item]


async def queue_metrics(db: AsyncSession) -> tuple[int, float | None, dict[str, int]]:
    now = utcnow()
    depth = await db.scalar(
        select(func.count()).select_from(ProcessingJob).where(ProcessingJob.status == "queued")
    )
    oldest = await db.scalar(
        select(ProcessingJob.queued_at)
        .where(ProcessingJob.status == "queued")
        .order_by(ProcessingJob.queued_at.asc())
        .limit(1)
    )
    oldest_age = (now - oldest).total_seconds() if oldest else None
    counts_rows = await db.execute(
        select(ProcessingJob.status, func.count()).group_by(ProcessingJob.status)
    )
    counts = {row[0]: row[1] for row in counts_rows.all()}
    return int(depth or 0), oldest_age, counts
