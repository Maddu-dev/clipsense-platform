import asyncio
import shutil
import tempfile
import time
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.embeddings import get_embedder
from app.jobs import fenced_checkpoint, fenced_complete_attempt
from app.logging import Timer
from app.metrics import (
    COMPUTE_SECONDS,
    MEDIA_PROCESSED_SECONDS,
    STAGE_DURATION,
)
from app.models import (
    Chapter,
    JobAttempt,
    MediaAsset,
    ProcessingJob,
    StageCheckpoint,
    TranscriptSegment,
)
from app.storage import StorageService
from worker.media import MediaDurationError, extract_audio, probe_media
from worker.summarize import build_summarizer
from worker.transcribe import FasterWhisperTranscriber, MockTranscriber


class ShutdownRequested(Exception):
    pass


class Pipeline:
    def __init__(self, settings=None, storage: StorageService | None = None) -> None:
        self.settings = settings or get_settings()
        self.storage = storage or StorageService(self.settings)
        self.summarizer = build_summarizer(self.settings.worker_mode)
        self.transcriber = (
            MockTranscriber()
            if self.settings.worker_mode == "mock"
            else FasterWhisperTranscriber(
                self.settings.whisper_model,
                self.settings.whisper_device,
                self.settings.whisper_compute_type,
            )
        )

    async def warmup(self) -> float:
        timer = Timer()
        if self.settings.worker_mode == "real" and hasattr(self.transcriber, "load"):
            await asyncio.to_thread(self.transcriber.load)
        get_embedder()
        return timer.elapsed_ms()

    async def _checkpoint_exists(self, db: AsyncSession, job_id, stage: str) -> bool:
        existing = await db.scalar(
            select(StageCheckpoint.id).where(
                StageCheckpoint.job_id == job_id, StageCheckpoint.stage == stage
            )
        )
        return existing is not None

    async def _check_shutdown(self, should_stop) -> None:
        if should_stop and should_stop():
            raise ShutdownRequested()

    async def _check_lease(self, lease_check) -> None:
        if lease_check is not None:
            await lease_check()

    async def run(
        self,
        db: AsyncSession,
        job: ProcessingJob,
        attempt: JobAttempt,
        should_stop=None,
        lease_check=None,
    ) -> None:
        settings = self.settings
        durations: dict[str, float] = {}
        media = await db.get(MediaAsset, job.media_id)
        if media is None:
            raise RuntimeError("Media asset no longer exists.")

        with tempfile.TemporaryDirectory(prefix="clipsense-") as tmp:
            tmp_path = Path(tmp)
            video_path = tmp_path / "input.mp4"
            audio_path = tmp_path / "audio.wav"

            # Stage 1: extract
            job.status = "transcribing"
            job.current_stage = "transcribing"
            media.status = "transcribing"
            await self._check_lease(lease_check)
            await db.commit()
            await self._check_shutdown(should_stop)

            timer = Timer()
            if not await self._checkpoint_exists(db, job.id, "extract"):
                await asyncio.to_thread(self.storage.materialize, media.media_uri, video_path)
                info = await probe_media(video_path)
                if info["duration_seconds"] > settings.max_duration_seconds:
                    raise MediaDurationError(
                        f"Media duration {info['duration_seconds']:.1f}s exceeds limit."
                    )
                media.duration_seconds = info["duration_seconds"]
                await extract_audio(video_path, audio_path)
                artifact = self.storage.put_bytes(
                    f"artifacts/{media.id}/audio.wav",
                    await asyncio.to_thread(audio_path.read_bytes),
                    content_type="audio/wav",
                )
                await self._check_lease(lease_check)
                await fenced_checkpoint(
                    db,
                    job,
                    attempt,
                    "extract",
                    {"duration_seconds": media.duration_seconds},
                    artifact_uri=artifact,
                )
                await db.commit()
            durations["extract"] = timer.elapsed_ms()
            STAGE_DURATION.labels("extract", settings.worker_mode).observe(timer.elapsed_ms() / 1000)

            # Stage 2: transcribe
            await self._check_shutdown(should_stop)
            timer = Timer()
            if not await self._checkpoint_exists(db, job.id, "transcribe"):
                if not audio_path.exists():
                    await asyncio.to_thread(
                        self.storage.materialize,
                        self.storage.canonical_uri(f"artifacts/{media.id}/audio.wav"),
                        audio_path,
                    )
                transcript = await self.transcriber.transcribe(audio_path)
                artifact = await asyncio.to_thread(
                    self.storage.put_bytes,
                    f"artifacts/{media.id}/transcript.json",
                    transcript.model_dump_json().encode(),
                    content_type="application/json",
                )
                await self._check_lease(lease_check)
                await fenced_checkpoint(
                    db,
                    job,
                    attempt,
                    "transcribe",
                    {
                        **transcript.model_dump(),
                        "device_requested": getattr(self.transcriber, "device_requested", None),
                        "device_effective": getattr(self.transcriber, "device_effective", None),
                    },
                    artifact_uri=artifact,
                )
                await db.commit()
            else:
                ckpt = await db.scalar(
                    select(StageCheckpoint).where(
                        StageCheckpoint.job_id == job.id, StageCheckpoint.stage == "transcribe"
                    )
                )
                from worker.transcribe import TranscriptionResult

                transcript = TranscriptionResult.model_validate(ckpt.payload)
            durations["transcribe"] = timer.elapsed_ms()
            STAGE_DURATION.labels("transcribe", settings.worker_mode).observe(
                timer.elapsed_ms() / 1000
            )

            # Stage 3: summarize
            job.status = "summarizing"
            job.current_stage = "summarizing"
            media.status = "summarizing"
            await self._check_lease(lease_check)
            await db.commit()
            await self._check_shutdown(should_stop)

            timer = Timer()
            if not await self._checkpoint_exists(db, job.id, "summarize"):
                summary = await self.summarizer.summarize(transcript)
                artifact = await asyncio.to_thread(
                    self.storage.put_bytes,
                    f"artifacts/{media.id}/summary.json",
                    summary.model_dump_json().encode(),
                    content_type="application/json",
                )
                await self._check_lease(lease_check)
                await fenced_checkpoint(
                    db, job, attempt, "summarize", summary.model_dump(), artifact_uri=artifact
                )
                await db.commit()
            else:
                ckpt = await db.scalar(
                    select(StageCheckpoint).where(
                        StageCheckpoint.job_id == job.id, StageCheckpoint.stage == "summarize"
                    )
                )
                from app.schemas import SummaryOutput

                summary = SummaryOutput.model_validate(ckpt.payload)
            durations["summarize"] = timer.elapsed_ms()
            STAGE_DURATION.labels("summarize", settings.worker_mode).observe(
                timer.elapsed_ms() / 1000
            )

            # Stage 4: index (idempotent replacement of chapters + transcript segments)
            job.status = "indexing"
            job.current_stage = "indexing"
            media.status = "indexing"
            await self._check_lease(lease_check)
            await db.commit()
            await self._check_shutdown(should_stop)

            timer = Timer()
            embedder = get_embedder()
            texts = [s.text for s in transcript.segments]
            vectors = await asyncio.to_thread(embedder.embed, texts)
            durations["embed"] = timer.elapsed_ms()

            await db.execute(delete(TranscriptSegment).where(TranscriptSegment.media_id == media.id))
            await db.execute(delete(Chapter).where(Chapter.media_id == media.id))
            for seg, vec in zip(transcript.segments, vectors):
                db.add(
                    TranscriptSegment(
                        media_id=media.id,
                        job_id=job.id,
                        segment_index=seg.segment_index,
                        start_seconds=seg.start_seconds,
                        end_seconds=seg.end_seconds,
                        text=seg.text,
                        embedding=vec,
                    )
                )
            for idx, ch in enumerate(summary.chapters):
                db.add(
                    Chapter(
                        media_id=media.id,
                        job_id=job.id,
                        chapter_index=idx,
                        title=ch.title,
                        summary=ch.summary,
                        start_seconds=ch.start_seconds,
                        end_seconds=ch.end_seconds,
                    )
                )
            media.summary = summary.summary
            media.topics = summary.topics
            media.app_version = settings.app_version
            media.worker_version = settings.worker_version
            media.pipeline_version = settings.pipeline_version
            media.transcribe_model = transcript.model_name
            media.summary_model = self.summarizer.model_name
            media.embedding_model = embedder.model_name
            await self._check_lease(lease_check)
            await fenced_checkpoint(
                db,
                job,
                attempt,
                "index",
                {"segment_count": len(transcript.segments), "chapter_count": len(summary.chapters)},
            )
            await fenced_complete_attempt(db, job, attempt, durations)

            compute_s = sum(durations.values()) / 1000.0
            COMPUTE_SECONDS.labels(settings.worker_mode).inc(compute_s)
            MEDIA_PROCESSED_SECONDS.labels(settings.worker_mode).inc(media.duration_seconds)
            STAGE_DURATION.labels("index", settings.worker_mode).observe(
                durations["embed"] / 1000
            )
            _ = time
            _ = shutil
