import uuid
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from ..auth import require_admin
from ..db import get_db
from ..models import MediaAsset
from ..schemas import MediaDetail, MediaListItem

router = APIRouter(prefix="/api/v1/media", tags=["media"])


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
    return list((await db.execute(stmt)).scalars().all())


@router.get("/{media_id}", response_model=MediaDetail)
async def get_media(media_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> MediaAsset:
    media = await db.scalar(
        select(MediaAsset)
        .where(MediaAsset.id == media_id)
        .options(selectinload(MediaAsset.segments), selectinload(MediaAsset.chapters))
    )
    if media is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    return media


@router.delete("/{media_id}", status_code=204, dependencies=[Depends(require_admin)])
async def delete_media(media_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> None:
    media = await db.get(MediaAsset, media_id)
    if media is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    if media.is_sample:
        raise HTTPException(status_code=400, detail="Curated sample videos cannot be deleted.")
    await db.delete(media)
    await db.commit()
