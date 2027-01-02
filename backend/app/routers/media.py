import asyncio
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..auth import require_admin
from ..config import get_settings
from ..db import get_db
from ..models import MediaAsset
from ..schemas import MediaDetail, MediaListItem
from ..storage import StorageService

router = APIRouter(prefix="/api/v1/media", tags=["media"])
logger = logging.getLogger(__name__)
storage = StorageService(get_settings())


def with_playback(item: MediaAsset) -> MediaListItem:
    schema = MediaListItem.model_validate(item)
    schema.playback_url = storage.playback_url(item.media_uri)
    schema.thumbnail_playback_url = storage.playback_url(item.thumbnail_uri)
    return schema


@router.get("", response_model=list[MediaListItem])
async def list_media(
    q: str | None = Query(default=None, max_length=200),
    topic: str | None = Query(default=None, max_length=100),
    status: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> list[MediaAsset]:
    stmt = select(MediaAsset).order_by(MediaAsset.is_sample.desc(), MediaAsset.created_at.desc())
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(MediaAsset.title.ilike(like), MediaAsset.description.ilike(like)))
    if topic:
        stmt = stmt.where(MediaAsset.topics.contains([topic.strip()]))
    if status:
        stmt = stmt.where(MediaAsset.status == status)
    rows = list((await db.execute(stmt)).scalars().all())
    return [with_playback(m) for m in rows]


@router.get("/{media_id}", response_model=MediaDetail)
async def get_media(media_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> MediaDetail:
    media = await db.scalar(
        select(MediaAsset)
        .where(MediaAsset.id == media_id)
        .options(selectinload(MediaAsset.segments), selectinload(MediaAsset.chapters))
    )
    if media is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    detail = MediaDetail.model_validate(media)
    detail.playback_url = storage.playback_url(media.media_uri)
    detail.thumbnail_playback_url = storage.playback_url(media.thumbnail_uri)
    return detail


@router.delete("/{media_id}", status_code=204, dependencies=[Depends(require_admin)])
async def delete_media(media_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> None:
    media = await db.get(MediaAsset, media_id)
    if media is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    if media.is_sample:
        raise HTTPException(status_code=400, detail="Curated sample videos cannot be deleted.")
    await db.delete(media)
    await db.commit()
    try:
        deleted = await asyncio.to_thread(storage.delete_prefix, f"uploads/{media_id}/") + await asyncio.to_thread(
            storage.delete_prefix, f"artifacts/{media_id}/"
        )
        logger.info("Deleted %d storage objects for media %s", deleted, media_id)
    except Exception:
        logger.exception("Failed to clean storage artifacts for media %s", media_id)
