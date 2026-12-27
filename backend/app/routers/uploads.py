import logging
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import ClientDisconnect

from worker.media import ALLOWED_CONTENT_TYPES, ALLOWED_EXTENSIONS

from ..auth import require_admin
from ..config import get_settings
from ..db import get_db
from ..jobs import get_or_create_job
from ..logging import media_id_var
from ..models import MediaAsset, ProcessingJob
from ..queue import JobQueue
from ..schemas import ConfirmUploadRequest, JobSchema, PresignRequest, PresignResponse
from ..storage import StorageService

router = APIRouter(prefix="/api/v1/uploads", tags=["uploads"])
logger = logging.getLogger(__name__)

settings = get_settings()
storage = StorageService(settings)
queue = JobQueue.from_url(settings.resolved_redis_url)


def ensure_gpu_online() -> None:
    if not settings.live_gpu_enabled:
        raise HTTPException(
            status_code=503,
            detail="Live GPU processing is currently offline. Sample videos remain fully available.",
        )


def key_for_media(media_id: uuid.UUID, filename: str) -> str:
    ext = Path(filename).suffix.lower()
    safe_ext = ext if ext in ALLOWED_EXTENSIONS else ".mp4"
    return f"uploads/{media_id}/original{safe_ext}"


@router.post("/presign", response_model=PresignResponse, dependencies=[Depends(require_admin)])
async def presign_upload(
    body: PresignRequest, db: AsyncSession = Depends(get_db)
) -> PresignResponse:
    ensure_gpu_online()
    ext = Path(body.filename).suffix.lower()
    if body.content_type not in ALLOWED_CONTENT_TYPES and ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=415, detail="Unsupported media type.")
    if body.size_bytes > settings.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum size of {settings.max_upload_bytes // (1024 * 1024)} MiB.",
        )
    existing = await db.scalar(
        select(ProcessingJob).where(ProcessingJob.idempotency_key == body.idempotency_key)
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="Upload already confirmed for this idempotency key.")

    media_id = uuid.uuid4()
    key = key_for_media(media_id, body.filename)
    media = MediaAsset(
        id=media_id,
        title=body.title,
        description=body.description,
        duration_seconds=0.0,
        status="queued",
        is_sample=False,
        media_uri=storage.canonical_uri(key),
        license="User uploaded",
    )
    db.add(media)
    await db.commit()
    media_id_var.set(str(media_id))

    upload_url, headers = storage.presign_upload(key, body.content_type)
    return PresignResponse(
        media_id=media_id,
        upload_url=upload_url,
        object_key=key,
        headers=headers,
    )


@router.put("/local/{key:path}", dependencies=[Depends(require_admin)])
async def local_upload(
    key: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    content_type: str | None = Header(default=None),
) -> dict:
    if settings.storage_backend != "local":
        raise HTTPException(status_code=404, detail="Not found.")
    if not key.startswith("uploads/"):
        raise HTTPException(status_code=403, detail="Invalid upload path.")
    media = await db.scalar(
        select(MediaAsset).where(MediaAsset.media_uri == f"local://{key}")
    )
    if media is None:
        raise HTTPException(
            status_code=404, detail="No pending upload exists for this key."
        )
    if media.status != "queued":
        raise HTTPException(
            status_code=409, detail="This upload has already been received."
        )
    if content_type is not None and content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(status_code=415, detail="Unsupported media type.")
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in request.stream():
            total += len(chunk)
            if total > settings.max_upload_bytes:
                raise HTTPException(status_code=413, detail="Upload exceeds maximum allowed size.")
            chunks.append(chunk)
    except ClientDisconnect as exc:
        raise HTTPException(status_code=499, detail="Client disconnected.") from exc
    data = b"".join(chunks)
    if not data:
        raise HTTPException(status_code=400, detail="Empty upload.")
    storage.save_local_upload(key, data)
    return {"key": key, "size_bytes": total, "content_type": content_type}


@router.post("/confirm", response_model=JobSchema, dependencies=[Depends(require_admin)])
async def confirm_upload(
    body: ConfirmUploadRequest, db: AsyncSession = Depends(get_db)
) -> ProcessingJob:
    """Confirm a completed direct-to-storage upload.

    Flow: presign -> client uploads to storage -> this endpoint verifies the object
    exists via HeadObject -> creates the durable PostgreSQL job -> publishes the job
    ID to Redis. Media validation with ffprobe happens in the worker, which downloads
    the object by its canonical URI before processing.
    """
    ensure_gpu_online()
    media_id_var.set(str(body.media_id))
    media = await db.get(MediaAsset, body.media_id)
    if media is None:
        raise HTTPException(status_code=404, detail="Upload not found.")

    existing = await db.scalar(
        select(ProcessingJob).where(ProcessingJob.idempotency_key == body.idempotency_key)
    )
    if existing is not None:
        return existing

    try:
        key = StorageService.key_from_uri(media.media_uri)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Media has no valid storage URI.") from exc

    head = storage.head_object(key)
    if head is None:
        raise HTTPException(status_code=400, detail="Media file has not been uploaded yet.")

    job, created = await get_or_create_job(db, media.id, body.idempotency_key)
    await db.commit()
    if created:
        await queue.enqueue(job.id)
    logger.info("Confirmed upload for media %s, job %s (created=%s)", media.id, job.id, created)
    return job
