import uuid
from datetime import timedelta
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from app.config import get_settings
from app.jobs import (
    InvalidTransitionError,
    backoff_seconds,
    ensure_transition,
    fail_attempt,
    get_or_create_job,
    reconcile_jobs,
    release_job_lease,
    save_checkpoint,
    try_lease_job,
)
from app.models import (
    Chapter,
    JobAttempt,
    MediaAsset,
    ProcessingJob,
    StageCheckpoint,
    TranscriptSegment,
    utcnow,
)
from app.queue import JobQueue
from worker.pipeline import Pipeline, ShutdownRequested
from worker.runner import WorkerRunner


def test_explicit_state_machine_transitions():
    ensure_transition("queued", "leased")
    ensure_transition("transcribing", "summarizing")
    ensure_transition("indexing", "ready")
    with pytest.raises(InvalidTransitionError):
        ensure_transition("queued", "ready")
    with pytest.raises(InvalidTransitionError):
        ensure_transition("ready", "transcribing")
    with pytest.raises(InvalidTransitionError):
        ensure_transition("indexing", "leased")


def test_bounded_exponential_backoff():
    assert backoff_seconds(1, base=2, cap=60) == 2
    assert backoff_seconds(2, base=2, cap=60) == 4
    assert backoff_seconds(3, base=2, cap=60) == 8
    assert backoff_seconds(20, base=2, cap=60) == 60


@pytest.mark.asyncio
async def test_idempotency_key_prevents_duplicate_jobs(clean_db: AsyncSession):
    media = MediaAsset(title="Idem", media_uri="local://x.mp4")
    clean_db.add(media)
    await clean_db.flush()
    j1, created1 = await get_or_create_job(clean_db, media.id, "same-key")
    j2, created2 = await get_or_create_job(clean_db, media.id, "same-key")
    assert created1 is True and created2 is False
    assert j1.id == j2.id


@pytest.mark.asyncio
async def test_abandoned_job_recovery_and_dead_letter(clean_db: AsyncSession):
    settings = get_settings()
    media = MediaAsset(title="Recover", media_uri="local://x.mp4", status="queued")
    clean_db.add(media)
    await clean_db.flush()
    job, _ = await get_or_create_job(clean_db, media.id, "recover-key", max_attempts=2)
    await clean_db.commit()

    leased = await try_lease_job(clean_db, job.id, "worker-a", lease_seconds=60)
    assert leased is not None
    job, _ = leased
    # Simulate worker crash: lease expires without completion
    job.lease_expires_at = utcnow() - timedelta(seconds=5)
    await clean_db.commit()

    stats = await reconcile_jobs(clean_db)
    assert stats["expired_recovered"] == 1
    await clean_db.refresh(job)
    assert job.status == "queued"
    assert job.next_retry_at is not None

    # Second attempt also abandoned -> dead-lettered because attempt_count (2) >= max_attempts (2)
    job.next_retry_at = None
    await clean_db.commit()
    leased2 = await try_lease_job(clean_db, job.id, "worker-b", lease_seconds=60)
    assert leased2 is not None
    job2, _ = leased2
    job2.lease_expires_at = utcnow() - timedelta(seconds=5)
    await clean_db.commit()
    stats2 = await reconcile_jobs(clean_db)
    assert stats2["dead_lettered"] == 1
    await clean_db.refresh(job2)
    assert job2.status == "dead_letter"
    await clean_db.refresh(media)
    assert media.status == "failed"


@pytest.mark.asyncio
async def test_non_retryable_failure_goes_straight_to_dead_letter(clean_db: AsyncSession):
    media = MediaAsset(title="Bad", media_uri="local://x.mp4")
    clean_db.add(media)
    await clean_db.flush()
    job, _ = await get_or_create_job(clean_db, media.id, "fail-fast")
    await clean_db.commit()
    leased = await try_lease_job(clean_db, job.id, "worker-a", 60)
    assert leased is not None
    job, attempt = leased
    outcome = await fail_attempt(clean_db, job, attempt, "corrupt container", retryable=False)
    assert outcome == "dead_letter"
    assert "corrupt" in (job.error_message or "")


@pytest.mark.asyncio
async def test_graceful_shutdown_releases_lease_and_resumes_from_checkpoint(
    clean_db: AsyncSession, redis_queue: JobQueue, sample_video_file
):
    settings = get_settings()
    media = MediaAsset(title="Graceful", media_uri=f"local://{sample_video_file.name}", status="queued")
    from app.storage import StorageService

    storage = StorageService(settings)
    storage.save_local_upload(sample_video_file.name, sample_video_file.read_bytes())
    clean_db.add(media)
    await clean_db.flush()
    job, _ = await get_or_create_job(clean_db, media.id, "graceful-key")
    await clean_db.commit()
    await redis_queue.enqueue(job.id)

    leased = await try_lease_job(clean_db, job.id, "worker-old", 60)
    assert leased is not None
    job, attempt = leased

    calls = {"n": 0}

    def stop_after_extract():
        calls["n"] += 1
        return calls["n"] > 1

    pipeline = Pipeline(settings)
    with pytest.raises(ShutdownRequested):
        await pipeline.run(clean_db, job, attempt, should_stop=stop_after_extract)

    ckpt = await clean_db.scalar(
        select(StageCheckpoint).where(
            StageCheckpoint.job_id == job.id, StageCheckpoint.stage == "extract"
        )
    )
    assert ckpt is not None
    await release_job_lease(clean_db, job, attempt)
    await clean_db.refresh(job)
    assert job.status == "queued"
    assert job.attempt_count == 1  # attempt history stays monotonic
    assert job.failure_count == 0  # graceful release does not consume retry budget

    # Replacement worker resumes from checkpoint and completes without duplicating records
    runner = WorkerRunner()
    runner.pipeline = Pipeline(settings)
    raw = await redis_queue.claim("worker-new", timeout=1)
    if raw is None:
        await redis_queue.enqueue(job.id)
        raw = await redis_queue.claim("worker-new", timeout=1)
    assert raw is not None
    # lease worker-new manually via runner's settings
    settings.worker_id = "worker-new"
    await runner.process_one(raw)

    seg_count = await clean_db.scalar(
        select(func.count()).select_from(TranscriptSegment).where(TranscriptSegment.media_id == media.id)
    )
    ch_count = await clean_db.scalar(
        select(func.count()).select_from(Chapter).where(Chapter.media_id == media.id)
    )
    ckpt_count = await clean_db.scalar(
        select(func.count()).select_from(StageCheckpoint).where(StageCheckpoint.job_id == job.id)
    )
    assert seg_count == 3
    assert ch_count == 2
    assert ckpt_count == 4


@pytest.mark.asyncio
async def test_retrying_summarize_stage_does_not_duplicate_segments_or_chapters(
    clean_db: AsyncSession, sample_video_file
):
    from app.storage import StorageService

    settings = get_settings()
    storage = StorageService(settings)
    storage.save_local_upload(sample_video_file.name, sample_video_file.read_bytes())
    media = MediaAsset(title="RetryStage", media_uri=f"local://{sample_video_file.name}")
    clean_db.add(media)
    await clean_db.flush()
    job, _ = await get_or_create_job(clean_db, media.id, "retry-stage-key")
    await clean_db.commit()
    leased = await try_lease_job(clean_db, job.id, "w1", 60)
    assert leased is not None
    job, attempt = leased
    pipeline = Pipeline(settings)

    class FlakySummarizer:
        model_name = "flaky"
        calls = 0

        async def summarize(self, transcript):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("transient model timeout")
            from worker.summarize import MockSummarizer

            return await MockSummarizer().summarize(transcript)

    flaky = FlakySummarizer()
    pipeline.summarizer = flaky
    with pytest.raises(RuntimeError):
        await pipeline.run(clean_db, job, attempt)
    await fail_attempt(clean_db, job, attempt, "transient model timeout")
    job.next_retry_at = None
    await clean_db.commit()

    leased2 = await try_lease_job(clean_db, job.id, "w1", 60)
    assert leased2 is not None
    job2, attempt2 = leased2
    await pipeline.run(clean_db, job2, attempt2)

    seg_count = await clean_db.scalar(
        select(func.count()).select_from(TranscriptSegment).where(TranscriptSegment.media_id == media.id)
    )
    ch_count = await clean_db.scalar(
        select(func.count()).select_from(Chapter).where(Chapter.media_id == media.id)
    )
    checkpoints = (
        await clean_db.execute(
            select(StageCheckpoint.stage).where(StageCheckpoint.job_id == job.id)
        )
    ).scalars().all()
    assert seg_count == 3
    assert ch_count == 2
    assert sorted(checkpoints) == ["extract", "index", "summarize", "transcribe"]
    _ = JobAttempt, ProcessingJob, uuid
