import logging
import uuid
from datetime import datetime, timedelta, timezone
from sqlalchemy import and_, case, func, or_, select, update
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
    settings = get_settings()
    existing = await db.scalar(
        select(ProcessingJob).where(ProcessingJob.idempotency_key == idempotency_key)
    )
    if existing is not None:
        return existing, False
    job = ProcessingJob(
        media_id=media_id,
        idempotency_key=idempotency_key,
        status="queued",
        max_attempts=max_attempts or settings.max_attempts,
    )
    db.add(job)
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

    # Jobs sitting in 'queued' whose next_retry_at has passed and have no active lease
    stale_cutoff = now - timedelta(seconds=30)
    stale = (
        await db.execute(
            select(ProcessingJob.id).where(
                ProcessingJob.status == "queued",
                ProcessingJob.lease_owner.is_(None),
                or_(
                    ProcessingJob.next_retry_at.is_(None),
                    ProcessingJob.next_retry_at <= now,
                ),
                ProcessingJob.updated_at < stale_cutoff,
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
