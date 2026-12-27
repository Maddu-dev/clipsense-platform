import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .embeddings import get_embedder
from .models import TranscriptSegment
from .schemas import SearchResult


async def keyword_search(
    db: AsyncSession, media_id: uuid.UUID, query: str, limit: int = 10
) -> list[SearchResult]:
    pattern = f"%{query.strip()}%"
    stmt = (
        select(TranscriptSegment)
        .where(
            TranscriptSegment.media_id == media_id,
            TranscriptSegment.text.ilike(pattern),
        )
        .order_by(TranscriptSegment.start_seconds.asc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).scalars().all()
    q = query.strip().lower()
    results: list[SearchResult] = []
    for row in rows:
        occurrences = row.text.lower().count(q) if q else 0
        score = min(1.0, 0.5 + 0.15 * occurrences)
        results.append(
            SearchResult(
                segment_id=row.id,
                segment_index=row.segment_index,
                start_seconds=row.start_seconds,
                end_seconds=row.end_seconds,
                text=row.text,
                score=round(score, 4),
                match_type="keyword",
            )
        )
    results.sort(key=lambda r: (-r.score, r.start_seconds))
    return results


async def semantic_search(
    db: AsyncSession, media_id: uuid.UUID, query: str, limit: int = 8
) -> list[SearchResult]:
    embedder = get_embedder()
    query_vec = embedder.embed([query])[0]
    distance = TranscriptSegment.embedding.cosine_distance(query_vec).label("distance")
    stmt = (
        select(TranscriptSegment, distance)
        .where(
            TranscriptSegment.media_id == media_id,
            TranscriptSegment.embedding.is_not(None),
        )
        .order_by(distance.asc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    results: list[SearchResult] = []
    for seg, dist in rows:
        score = max(0.0, 1.0 - float(dist))
        results.append(
            SearchResult(
                segment_id=seg.id,
                segment_index=seg.segment_index,
                start_seconds=seg.start_seconds,
                end_seconds=seg.end_seconds,
                text=seg.text,
                score=round(score, 4),
                match_type="semantic",
            )
        )
    return results
