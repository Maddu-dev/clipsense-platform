import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

os.environ["DATABASE_URL"] = "postgresql+asyncpg://clipsense:clipsense@localhost:5432/clipsense_test"
os.environ["REDIS_URL"] = "redis://localhost:6379/1"
os.environ["EMBEDDING_PROVIDER"] = "hashing"
os.environ["WORKER_MODE"] = "mock"
os.environ["LOCAL_STORAGE_DIR"] = "/tmp/clipsense-test-storage"
os.environ["LIVE_GPU_ENABLED"] = "true"

from app.config import get_settings  # noqa: E402

get_settings.cache_clear()

from app.db import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base  # noqa: E402
from app.queue import JobQueue  # noqa: E402
from scripts.seed import SAMPLE_MEDIA_ID  # noqa: E402

TEST_DB_URL = os.environ["DATABASE_URL"]


@pytest_asyncio.fixture(scope="session")
async def test_engine():
    engine = create_async_engine(TEST_DB_URL, pool_size=5, max_overflow=5)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session(test_engine) -> AsyncIterator[AsyncSession]:
    session_factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
        await session.rollback()


@pytest_asyncio.fixture
async def clean_db(test_engine, db_session: AsyncSession):
    async with test_engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            await conn.execute(text(f'TRUNCATE TABLE "{table.name}" CASCADE'))
    yield db_session
    await db_session.rollback()


@pytest_asyncio.fixture
async def redis_queue() -> AsyncIterator[JobQueue]:
    client = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    await client.flushdb()
    queue = JobQueue(client)
    yield queue
    await client.flushdb()
    await client.aclose()


@pytest_asyncio.fixture
async def client(clean_db: AsyncSession, redis_queue: JobQueue) -> AsyncIterator[AsyncClient]:
    async def override_get_db():
        yield clean_db

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def seeded_sample(clean_db: AsyncSession) -> uuid.UUID:
    from app.embeddings import HashingEmbedder
    from app.models import Chapter, MediaAsset, TranscriptSegment
    from scripts.generate_sample import NARRATION

    embedder = HashingEmbedder()
    vectors = embedder.embed([n[2] for n in NARRATION])
    media = MediaAsset(
        id=SAMPLE_MEDIA_ID,
        title="ClipSense AI in 24 Seconds: Architecture & Search",
        description="Curated sample",
        topics=["AWS EKS", "pgvector"],
        duration_seconds=24.0,
        status="ready",
        is_sample=True,
        media_uri="/media/samples/clipsense-intro.mp4",
        thumbnail_uri="/media/samples/clipsense-intro.jpg",
        summary="ClipSense AI overview.",
        app_version="0.1.0",
        worker_version="0.1.0",
        pipeline_version="1.0.0",
        transcribe_model="faster-whisper-small",
        summary_model="Qwen/Qwen2.5-3B-Instruct",
        embedding_model="hashing-v1",
    )
    clean_db.add(media)
    for idx, ((start, end, text, _, _), vec) in enumerate(zip(NARRATION, vectors)):
        clean_db.add(
            TranscriptSegment(
                media_id=SAMPLE_MEDIA_ID,
                segment_index=idx,
                start_seconds=start,
                end_seconds=end,
                text=text,
                embedding=vec,
            )
        )
    clean_db.add(
        Chapter(
            media_id=SAMPLE_MEDIA_ID,
            chapter_index=0,
            title="Introduction",
            summary="Intro",
            start_seconds=0.0,
            end_seconds=6.0,
        )
    )
    await clean_db.commit()
    return SAMPLE_MEDIA_ID


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return {"Authorization": "Bearer dev-admin-token"}


@pytest.fixture
def sample_video_file() -> Path:
    path = Path("/tmp/clipsense-test-sample.mp4")
    if not path.exists():
        import subprocess

        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x180:d=3:r=15",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return path
