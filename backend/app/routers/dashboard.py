from datetime import datetime, timezone
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ..config import get_settings
from ..db import get_db
from ..jobs import ACTIVE_STATUSES, queue_metrics
from ..models import ProcessingJob, WorkerHeartbeat
from ..schemas import DashboardStatus, JobSchema, WorkerStatus

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"])
settings = get_settings()


@router.get("/status", response_model=DashboardStatus)
async def dashboard_status(db: AsyncSession = Depends(get_db)) -> DashboardStatus:
    depth, oldest_age, counts = await queue_metrics(db)
    active = list(
        (
            await db.execute(
                select(ProcessingJob)
                .where(ProcessingJob.status.in_(ACTIVE_STATUSES))
                .order_by(ProcessingJob.started_at.desc())
            )
        ).scalars().all()
    )
    recent = list(
        (
            await db.execute(
                select(ProcessingJob).order_by(ProcessingJob.created_at.desc()).limit(10)
            )
        ).scalars().all()
    )
    now = datetime.now(timezone.utc)
    workers = []
    for w in (await db.execute(select(WorkerHeartbeat).order_by(WorkerHeartbeat.worker_id))).scalars().all():
        if (now - w.updated_at).total_seconds() > 45:
            continue
        workers.append(WorkerStatus.model_validate(w))

    return DashboardStatus(
        live_gpu_enabled=settings.live_gpu_enabled,
        offline_message=None if settings.live_gpu_enabled else "Live GPU processing is currently offline.",
        queue_depth=depth,
        oldest_queued_seconds=round(oldest_age, 1) if oldest_age is not None else None,
        active_jobs=[JobSchema.model_validate(j) for j in active],
        recent_jobs=[JobSchema.model_validate(j) for j in recent],
        app_version=settings.app_version,
        pipeline_version=settings.pipeline_version,
        workers=workers,
        totals=counts,
    )
