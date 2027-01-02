import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.jobs import (
    InvalidTransitionError,
    LeaseLostError,
    backoff_seconds,
    complete_attempt,
    ensure_transition,
    fail_attempt,
    fenced_checkpoint,
    fenced_complete_attempt,
    fenced_fail_attempt,
    fenced_guard,
    get_or_create_job,
    heartbeat,
    reconcile_jobs,
    release_job_lease,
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
    runner = WorkerRunner(worker_id="worker-new")
    raw = await redis_queue.claim("worker-new", timeout=1)
    if raw is None:
        await redis_queue.enqueue(job.id)
        raw = await redis_queue.claim("worker-new", timeout=1)
    assert raw is not None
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


@pytest.mark.asyncio
async def test_manual_retry_after_dead_letter_completes_without_attempt_conflict(
    clean_db: AsyncSession, client, admin_headers
):
    media = MediaAsset(title="RetryMe", media_uri="local://x.mp4")
    clean_db.add(media)
    await clean_db.flush()
    job, _ = await get_or_create_job(clean_db, media.id, "manual-retry-key", max_attempts=2)
    await clean_db.commit()

    for _ in range(2):
        leased = await try_lease_job(clean_db, job.id, "worker-a", 60)
        assert leased is not None
        failed_job, attempt = leased
        await fail_attempt(clean_db, failed_job, attempt, "transient boom")
        await clean_db.refresh(failed_job)
        if failed_job.status == "queued":
            failed_job.next_retry_at = None
            await clean_db.commit()
    await clean_db.refresh(job)
    assert job.status == "dead_letter"
    assert job.attempt_count == 2

    unauth = await client.post(f"/api/v1/jobs/{job.id}/retry")
    assert unauth.status_code == 401
    res = await client.post(f"/api/v1/jobs/{job.id}/retry", headers=admin_headers)
    assert res.status_code == 200
    await clean_db.refresh(job)
    assert job.status == "queued"
    assert job.failure_count == 0
    assert job.error_message is None
    assert job.attempt_count == 2  # monotonic: retry resets the budget, not history

    leased = await try_lease_job(clean_db, job.id, "worker-b", 60)
    assert leased is not None
    job3, attempt3 = leased
    assert job3.attempt_count == 3
    assert attempt3.attempt_number == 3  # no (job_id, attempt_number) unique violation
    job3.status = "indexing"  # stages ran; completing from the final stage
    await clean_db.flush()
    await complete_attempt(clean_db, job3, attempt3, {"extract": 1.0})
    await clean_db.refresh(job)
    assert job.status == "ready"
    await clean_db.refresh(media)
    assert media.status == "ready"


@pytest.mark.asyncio
async def test_lease_fencing_rejects_writes_from_displaced_worker(clean_db: AsyncSession):
    media = MediaAsset(title="Fence", media_uri="local://x.mp4")
    clean_db.add(media)
    await clean_db.flush()
    job, _ = await get_or_create_job(clean_db, media.id, "fence-key")
    await clean_db.commit()

    leased_a = await try_lease_job(clean_db, job.id, "worker-a", 60)
    assert leased_a is not None
    job_a, attempt_a = leased_a

    # Worker A stalls past its lease; worker B legitimately takes the job over.
    job_a.lease_expires_at = utcnow() - timedelta(seconds=1)
    await clean_db.commit()
    leased_b = await try_lease_job(clean_db, job.id, "worker-b", 60)
    assert leased_b is not None
    job_b, attempt_b = leased_b
    assert job_b.lease_owner == "worker-b"
    assert job_b.attempt_count == 2

    # The zombie (worker A, attempt 1) is fenced off every state-changing write.
    with pytest.raises(LeaseLostError):
        await fenced_checkpoint(clean_db, job_a, attempt_a, "extract", {})
    with pytest.raises(LeaseLostError):
        await fenced_complete_attempt(clean_db, job_a, attempt_a, {"extract": 1.0})
    with pytest.raises(LeaseLostError):
        await fenced_fail_attempt(clean_db, job_a, attempt_a, "zombie failure")

    # Worker B's ownership and the attempt history are untouched.
    attempts = (
        await clean_db.execute(select(JobAttempt).where(JobAttempt.job_id == job.id))
    ).scalars().all()
    assert sorted(a.attempt_number for a in attempts) == [1, 2]
    assert {a.status for a in attempts} == {"running"}
    await clean_db.refresh(job_b)
    assert job_b.status == "leased"
    assert job_b.lease_owner == "worker-b"
    assert job_b.attempt_count == 2

    # Worker B can still complete its own attempt normally.
    job_b.status = "indexing"  # stages ran; completing from the final stage
    await clean_db.flush()
    await fenced_complete_attempt(clean_db, job_b, attempt_b, {"extract": 1.0})
    await clean_db.refresh(job_b)
    assert job_b.status == "ready"
    await clean_db.refresh(media)
    assert media.status == "ready"


@pytest.mark.asyncio
async def test_zombie_worker_cannot_flip_media_status(clean_db: AsyncSession):
    """A worker that lost its lease cannot commit media stage transitions."""
    media = MediaAsset(title="FenceMedia", media_uri="local://x.mp4", status="queued")
    clean_db.add(media)
    await clean_db.flush()
    job, _ = await get_or_create_job(clean_db, media.id, "fence-media-key")
    await clean_db.commit()

    leased_a = await try_lease_job(clean_db, job.id, "worker-a", 60)
    assert leased_a is not None
    job_a, attempt_a = leased_a
    job_a.lease_expires_at = utcnow() - timedelta(seconds=1)
    await clean_db.commit()

    leased_b = await try_lease_job(clean_db, job.id, "worker-b", 60)
    assert leased_b is not None
    _, attempt_b = leased_b
    await clean_db.refresh(media)
    assert media.status == "transcribing"  # worker B's lease already flipped it

    pipeline = Pipeline(get_settings())

    async def stale_lease_check() -> None:
        await fenced_guard(clean_db, job.id, "worker-a", attempt_a.attempt_number)

    # The pipeline runs this guard before committing any job/media stage change:
    # worker A is fenced off and the media row keeps worker B's state.
    with pytest.raises(LeaseLostError):
        await pipeline._check_lease(stale_lease_check)
    await clean_db.refresh(media)
    assert media.status == "transcribing"

    async def live_lease_check() -> None:
        await fenced_guard(clean_db, job.id, "worker-b", attempt_b.attempt_number)

    await pipeline._check_lease(live_lease_check)  # current lease holder passes


@pytest.mark.asyncio
async def test_heartbeat_never_extends_expired_lease(clean_db: AsyncSession):
    media = MediaAsset(title="Strict", media_uri="local://x.mp4")
    clean_db.add(media)
    await clean_db.flush()
    job, _ = await get_or_create_job(clean_db, media.id, "strict-expiry-key")
    await clean_db.commit()
    leased = await try_lease_job(clean_db, job.id, "worker-a", 60)
    assert leased is not None
    job, _ = leased

    expired_at = utcnow() - timedelta(seconds=1)
    job.lease_expires_at = expired_at
    await clean_db.commit()

    ok = await heartbeat(clean_db, job.id, "worker-a", 60)
    assert ok is False
    await clean_db.refresh(job)
    assert job.lease_expires_at <= expired_at  # not resurrected
    assert job.lease_owner == "worker-a"  # takeover still needs the reconciler/rival path


@pytest.mark.asyncio
async def test_heartbeat_loop_survives_database_failures(clean_db: AsyncSession, monkeypatch):
    """Heartbeat exceptions must not kill the loop or the worker; after repeated
    failures the pipeline is signalled to stop at the next safe boundary."""
    import asyncio

    import worker.runner as runner_module

    async def failing_heartbeat(*args, **kwargs):
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(runner_module, "heartbeat", failing_heartbeat)
    monkeypatch.setattr(get_settings(), "heartbeat_seconds", 0.05)

    runner = WorkerRunner(worker_id="worker-hb")
    task = asyncio.create_task(runner.heartbeat_loop(uuid.uuid4(), uuid.uuid4()))
    await asyncio.wait_for(runner.lease_lost_event.wait(), timeout=5)
    await asyncio.wait_for(task, timeout=5)
    assert task.exception() is None  # the loop exited cleanly, it did not crash


@pytest.mark.asyncio
async def test_future_dated_retry_is_acked_and_republished_when_due(
    clean_db: AsyncSession, redis_queue: JobQueue, monkeypatch
):
    """A future-dated retry is acked out of the worker's processing list, and the
    reconciler republishes the job once next_retry_at comes due."""
    media = MediaAsset(title="FutureRetry", media_uri="local://x.mp4", status="queued")
    clean_db.add(media)
    await clean_db.flush()
    job, _ = await get_or_create_job(clean_db, media.id, "future-retry-key")
    await clean_db.commit()
    await redis_queue.enqueue(job.id)

    runner = WorkerRunner(worker_id="worker-retry")

    async def failing_run(*args, **kwargs):
        raise RuntimeError("transient compute error")

    monkeypatch.setattr(runner.pipeline, "run", failing_run)

    raw = await redis_queue.claim("worker-retry", timeout=1)
    assert raw is not None
    await runner.process_one(raw)

    await clean_db.refresh(job)
    assert job.status == "queued"
    assert job.failure_count == 1
    assert job.next_retry_at is not None and job.next_retry_at > utcnow()

    # The delivery was acked out of the processing list and NOT requeued early.
    processing = await redis_queue.redis.llen(redis_queue.processing_list("worker-retry"))
    assert processing == 0
    assert await redis_queue.depth() == 0

    # Once the backoff elapses, the reconciler publishes the job again (the
    # runner's reconcile loop performs these exact steps).
    job.next_retry_at = utcnow() - timedelta(seconds=1)
    await clean_db.commit()
    stats = await reconcile_jobs(clean_db)
    assert str(job.id) in stats["stale_job_ids"]
    for stale_id in stats["stale_job_ids"]:
        await redis_queue.remove_from_processing_lists(stale_id)
        await redis_queue.enqueue(stale_id)
    assert await redis_queue.depth() == 1
