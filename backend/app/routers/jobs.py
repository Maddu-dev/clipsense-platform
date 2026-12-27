import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..auth import require_admin
from ..config import get_settings
from ..db import get_db
from ..jobs import transition_job
from ..models import MediaAsset, ProcessingJob
from ..queue import JobQueue
from ..schemas import JobDetail, JobSchema

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])
settings = get_settings()
queue = JobQueue.from_url(settings.resolved_redis_url)


@router.get("", response_model=list[JobSchema])
async def list_jobs(
    limit: int = Query(default=20, ge=1, le=100),
    status: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> list[ProcessingJob]:
    stmt = select(ProcessingJob).order_by(ProcessingJob.created_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(ProcessingJob.status == status)
    return list((await db.execute(stmt)).scalars().all())


@router.get("/{job_id}", response_model=JobDetail)
async def get_job(job_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> JobDetail:
    job = await db.scalar(
        select(ProcessingJob)
        .where(ProcessingJob.id == job_id)
        .options(selectinload(ProcessingJob.attempts))
    )
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    media = await db.get(MediaAsset, job.media_id)
    detail = JobDetail.model_validate(job)
    detail.media_title = media.title if media else None
    return detail


@router.post("/{job_id}/retry", response_model=JobSchema, dependencies=[Depends(require_admin)])
async def retry_job(job_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> ProcessingJob:
    job = await db.get(ProcessingJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.status not in ("failed", "dead_letter"):
        raise HTTPException(status_code=409, detail="Only failed or dead-lettered jobs can be retried.")
    # attempt_count stays monotonic: JobAttempt rows are unique per (job_id,
    # attempt_number), so resetting it would collide on the next lease. A manual
    # retry resets the retry budget instead.
    job.failure_count = 0
    job.error_message = None
    job.next_retry_at = None
    await transition_job(db, job, "queued", media_status="queued")
    await db.commit()
    await queue.enqueue(job.id)
    return job
