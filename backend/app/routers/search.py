import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..models import MediaAsset
from ..schemas import SearchResponse
from ..search import keyword_search, semantic_search

router = APIRouter(prefix="/api/v1/media", tags=["search"])


@router.get("/{media_id}/search", response_model=SearchResponse)
async def search_transcript(
    media_id: uuid.UUID,
    q: str = Query(min_length=1, max_length=300),
    mode: str = Query(default="keyword", pattern="^(keyword|semantic)$"),
    db: AsyncSession = Depends(get_db),
) -> SearchResponse:
    media = await db.get(MediaAsset, media_id)
    if media is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    if media.status != "ready":
        return SearchResponse(media_id=media_id, query=q, mode=mode, results=[])
    if mode == "semantic":
        results = await semantic_search(db, media_id, q)
    else:
        results = await keyword_search(db, media_id, q)
    return SearchResponse(media_id=media_id, query=q, mode=mode, results=results)
