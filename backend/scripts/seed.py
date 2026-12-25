"""Seed the curated public sample video, precomputed summary, chapters, transcript, and embeddings."""
import asyncio
import logging
import uuid
from pathlib import Path
from sqlalchemy import select
from app.config import get_settings
from app.db import SessionLocal
from app.embeddings import get_embedder
from app.models import Chapter, MediaAsset, TranscriptSegment
from app.storage import StorageService
from scripts.generate_sample import NARRATION, generate_sample

logger = logging.getLogger(__name__)
SAMPLE_MEDIA_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


async def seed() -> None:
    settings = get_settings()
    storage = StorageService(settings)
    video_path, thumb_path = await generate_sample(Path(settings.local_storage_dir) / "samples")
    video_uri = storage.put_bytes("samples/clipsense-intro.mp4", video_path.read_bytes(), "video/mp4")
    thumb_uri = storage.put_bytes("samples/clipsense-intro.jpg", thumb_path.read_bytes(), "image/jpeg")
    if settings.storage_backend == "local":
        video_uri = "samples/clipsense-intro.mp4"
        thumb_uri = "samples/clipsense-intro.jpg"

    embedder = get_embedder()
    texts = [n[2] for n in NARRATION]
    vectors = embedder.embed(texts)

    async with SessionLocal() as db:
        media = await db.get(MediaAsset, SAMPLE_MEDIA_ID)
        if media is None:
            media = MediaAsset(id=SAMPLE_MEDIA_ID)
            db.add(media)
        media.title = "ClipSense AI in 24 Seconds: Architecture & Search"
        media.description = (
            "A narrated overview of ClipSense AI's asynchronous single-GPU pipeline on AWS EKS, "
            "from Faster-Whisper transcription to pgvector semantic search and zero-downtime upgrades."
        )
        media.topics = ["AWS EKS", "GPU Processing", "Faster-Whisper", "pgvector", "Semantic Search"]
        media.duration_seconds = 24.0
        media.status = "ready"
        media.is_sample = True
        media.media_uri = storage.public_url(video_uri) if settings.storage_backend == "s3" else f"/media/{video_uri}"
        media.thumbnail_uri = storage.public_url(thumb_uri) if settings.storage_backend == "s3" else f"/media/{thumb_uri}"
        media.source_uri = "Self-generated with FFmpeg + CMU Flite (scripts/generate_sample.py)"
        media.license = "CC0-1.0 (self-generated; Flite voice under CMU permissive license)"
        media.summary = (
            "ClipSense AI is an asynchronous video-intelligence application on AWS EKS. "
            "A single GPU worker transcribes uploaded audio with Faster-Whisper, produces "
            "schema-validated summaries and chapters with an instruct model, and indexes "
            "transcript chunks in pgvector for hybrid keyword and semantic search. "
            "During upgrades, the public sample library, playback, and search stay online "
            "while submitted jobs checkpoint and resume automatically on the replacement worker."
        )
        media.app_version = settings.app_version
        media.worker_version = settings.worker_version
        media.pipeline_version = settings.pipeline_version
        media.transcribe_model = "faster-whisper-small (precomputed)"
        media.summary_model = "Qwen/Qwen2.5-3B-Instruct (precomputed)"
        media.embedding_model = embedder.model_name

        existing_segs = await db.scalar(
            select(TranscriptSegment.id).where(TranscriptSegment.media_id == SAMPLE_MEDIA_ID)
        )
        if existing_segs is None:
            for idx, ((start, end, text, _, _), vec) in enumerate(zip(NARRATION, vectors)):
                db.add(
                    TranscriptSegment(
                        media_id=SAMPLE_MEDIA_ID,
                        job_id=None,
                        segment_index=idx,
                        start_seconds=start,
                        end_seconds=end,
                        text=text,
                        embedding=vec,
                    )
                )
            chapter_defs = [
                (0, "Asynchronous Video Intelligence on EKS", "Introduction to the CPU-served public demo and ephemeral GPU pipeline.", 0.0, 6.0),
                (1, "Transcription and Structured Chapters", "How a single GPU worker runs Faster-Whisper and an instruct model.", 6.0, 12.0),
                (2, "Semantic Indexing with pgvector", "Embedding transcript chunks for hybrid keyword and semantic search.", 12.0, 18.0),
                (3, "Zero-Downtime Single-GPU Upgrades", "Checkpointing, job preservation, and automatic resume during worker replacement.", 18.0, 24.0),
            ]
            for idx, title, summary, start, end in chapter_defs:
                db.add(
                    Chapter(
                        media_id=SAMPLE_MEDIA_ID,
                        job_id=None,
                        chapter_index=idx,
                        title=title,
                        summary=summary,
                        start_seconds=start,
                        end_seconds=end,
                    )
                )
        await db.commit()
        logger.info("Seeded sample media %s with %d segments", SAMPLE_MEDIA_ID, len(texts))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(seed())
